"""Durable QQ text queue. Coalesce per route, retry inference only, never replay ambiguous sends."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import sqlite3
import time

import openai_brain_adapter as api
from shared_memory import original_text, bridge, memory_command
from task_guard import is_message_recalled
import xh_config as xc

DEBOUNCE = 1.2
TTL = 600


@contextmanager
def db():
    xc.DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(xc.DATA / "qq_queue.db", timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_mode=WAL")
        with conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY, bot INTEGER, route TEXT, backend TEXT, ids TEXT,
                body TEXT, created REAL, due REAL, retries INTEGER DEFAULT 0, state TEXT DEFAULT 'pending',
                UNIQUE(bot,route,ids))""")
            yield conn
    finally:
        conn.close()


def enqueue(cfg, route, ids, text, *, delayed=False):
    now = time.time()
    with db() as conn:
        conn.execute("INSERT OR IGNORE INTO jobs(bot,route,backend,ids,body,created,due) VALUES(?,?,?,?,?,?,?)",
                     (cfg["bot_qq"], route, xc.backend(cfg), json.dumps(ids), text, now,
                      now + (10 if delayed else DEBOUNCE)))


async def accept(event, cfg):
    mid = int(event.get("message_id") or 0)
    uid = int(event.get("user_id") or 0)
    if not mid or not uid or uid == cfg["bot_qq"] or is_message_recalled(mid):
        return
    text = original_text(event)
    if not text:
        return
    if event.get("message_type") == "group":
        gid = int(event.get("group_id") or 0)
        if not xc.group_allowed(cfg, gid):
            return
        segments = event.get("message", [])
        at = any(s.get("type") == "at" and str(s.get("data", {}).get("qq")) == str(cfg["bot_qq"])
                 for s in segments if isinstance(s, dict))
        called = at or f"[CQ:at,qq={cfg['bot_qq']}]" in str(event.get("raw_message", ""))
        if not called and not any(a and a in text for a in cfg.get("aliases", [])):
            return
        route = f"group_{gid}"
    elif event.get("message_type") == "private" and xc.private_allowed(cfg, uid):
        route = f"private_{uid}"
    else:
        return
    enqueue(cfg, route, [mid], text[:8000])


def process(route):
    cfg = xc.config(required=True)
    bot = cfg["bot_qq"]
    with db() as conn:
        rows = conn.execute("""SELECT * FROM jobs WHERE route=? AND state='pending' AND bot=?
                                ORDER BY id LIMIT 12""", (route, bot)).fetchall()
    now = time.time()
    if not rows or rows[0]["due"] > now:
        return
    # Keep each explicit memory write separate from adjacent questions and replies.
    memory_enabled = cfg.get("enable_memory") and route == f"private_{cfg['owner_qq']}"
    command = memory_enabled and memory_command(rows[0]["body"])
    batch = [rows[0]]
    for row in rows[1:]:
        if command or row["backend"] != rows[0]["backend"] or (memory_enabled and memory_command(row["body"])):
            break
        batch.append(row)
    merge_followup = not command and len(batch) == len(rows) and len(rows) < 12
    ids = {r["id"]: json.loads(r["ids"]) for r in batch}
    valid = [r for r in batch if now - r["created"] < TTL and not any(map(is_message_recalled, ids[r["id"]]))]
    with db() as conn:
        conn.executemany("UPDATE jobs SET state='cancelled',body='' WHERE id=?",
                         [(r["id"],) for r in batch if r not in valid])
    if not valid:
        return
    source = [i for r in valid for i in ids[r["id"]]]
    keys = [(r["id"],) for r in valid]
    body = "\n".join(r["body"] for r in valid)
    provider = valid[0]["backend"]

    def cancel_recalled(conn):
        # Never discard unaffected messages that shared the same inference.
        recalled = [(k,) for k, in keys if any(map(is_message_recalled, ids[k]))]
        if recalled:
            conn.executemany("UPDATE jobs SET state='cancelled',body='' WHERE id=? AND state='pending'", recalled)
        return bool(recalled)

    def ready():
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if cancel_recalled(conn):
                return False
            # A follow-up arrived while the model was answering. Recompute with both messages.
            if merge_followup and now - valid[0]["created"] < 30 and conn.execute(
                "SELECT 1 FROM jobs WHERE route=? AND bot=? AND state='pending' AND id>? AND backend=?",
                (route, bot, valid[-1]["id"], provider)).fetchone():
                return False
            conn.executemany("UPDATE jobs SET state='sending',body='' WHERE id=?", keys)
            return True

    try:
        if xc.backend(cfg) != provider or provider not in xc.API_BACKENDS:
            raise ValueError("后端已变更，取消旧任务")
        api.destination(route, cfg, "qq")
        if command:
            receipt = bridge.submit_command(dict(message_type="private", user_id=cfg["owner_qq"],
                message=body, message_id=source[0]), cfg["owner_qq"])
            confirmed = receipt and receipt.get("ingested") is True
            answer = "已保存。" if confirmed else "没有确认保存，请检查记忆服务或输入内容。"
            if not ready():
                return
            current = xc.config(required=True)
            ok = current["bot_qq"] == bot and api.send_text(api.destination(route, current, "qq"), answer, current)
            detail = "sent" if ok else "未送达"
        else:
            ok, detail = api.deliver(body, route, source_ids=source, backend_hint=provider,
                                     memory_query=body[:450], before_send=ready)
        if detail == "deferred":
            return
        if detail == "cancelled":
            # deliver() also checks recalls before ready() runs.
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if not cancel_recalled(conn):
                    conn.executemany("UPDATE jobs SET state='cancelled',body='' WHERE id=? AND state='pending'", keys)
            return
    except api.Retryable:
        count = valid[0]["retries"]
        if count < 3:
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if cancel_recalled(conn):
                    return
                conn.executemany("UPDATE jobs SET due=?, retries=retries+1 WHERE id=? AND state='pending'",
                                 [(time.time() + (5, 20, 60)[count], k) for (k,) in keys])
            return
        ok, detail = False, "已达到重试上限"
    except Exception as exc:
        ok, detail = False, type(exc).__name__
    with db() as conn:
        conn.executemany("UPDATE jobs SET state=?,body='' WHERE id=?", [("done" if ok else "failed", k) for k, in keys])
    if not ok:
        print("QQ 任务未送达", detail, flush=True)


async def worker():
    active = {}
    with db() as conn:
        conn.execute("UPDATE jobs SET state='unknown' WHERE state='sending'")
    try:
        while True:
            for route, task in list(active.items()):
                if task.done():
                    active.pop(route)
                    if task.exception():
                        print("任务异常", type(task.exception()).__name__, flush=True)
            with db() as conn:
                conn.execute("DELETE FROM jobs WHERE created<?", (time.time() - 86400,))
                routes = conn.execute("""SELECT route FROM jobs WHERE state='pending' AND bot=?
                     GROUP BY route HAVING MIN(due)<=? ORDER BY MIN(id)""",
                     (xc.config(required=True)["bot_qq"], time.time())).fetchall()
            for route, in routes:
                if route not in active and len(active) < 4:
                    active[route] = asyncio.create_task(asyncio.to_thread(process, route))
            await asyncio.sleep(0.4)
    finally:
        if active:
            await asyncio.gather(*active.values(), return_exceptions=True)
