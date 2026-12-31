"""Local, deterministic daily extraction. No external model calls."""
from contextlib import closing
from datetime import date, datetime, time, timedelta
import re
import sqlite3
import uuid

import xh_config as xc
from shared_memory import bridge, SECRET
from task_guard import is_message_recalled
from xinghui_io import state_lock, save_json

DECISIONS = re.compile(r"记住|以后|规则|决定|改成|喜欢|偏好|约定|别忘了|不要再|优先|默认")
TODOS = re.compile(r"待会|一会儿|明天|下次|还没|待办|计划|打算|回头|改天|先放着")
PRIVATE = re.compile(r"(?i)密码|密钥|验证码|token|cookie|api[_ -]?key|gh[pousr]_|github_pat_|[1-9]\d{7,}|[a-z]:[\\/]")


def _collect(day, owner, route):
    archive = xc.DATA / "chat_archive.db"
    if not owner or not archive.exists():
        return [], [], [], 0
    start = datetime.combine(day, time.min)
    ends = start + timedelta(days=1)
    decisions, todos, ids = [], [], []
    count = 0
    with closing(sqlite3.connect(archive.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        rows = db.execute("""SELECT id, msg_id, content FROM messages
            WHERE route_key=? AND sender_id=? AND role='user' AND ts>=? AND ts<? ORDER BY id""",
            (route, str(owner), start.timestamp(), ends.timestamp()))
        for row, mid, text in rows:
            if str(mid).lstrip("-").isdigit() and is_message_recalled(int(mid)):
                continue
            count += 1
            line = " ".join((text or "").replace("|||", " ").split())
            if SECRET.search(line) or PRIVATE.search(line):
                continue
            for pattern, result in ((DECISIONS, decisions), (TODOS, todos)):
                if len(result) < 8 and pattern.search(line) and line[:120] not in result:
                    result.append(line[:120])
                    if not ids or ids[-1] != row:
                        ids.append(row)
    return decisions, todos, ids, count


def _update_index(day, route, summary, ids):
    """Replace only this day's entry for this route. Preserve unrelated indexes."""
    import chat_archive
    with closing(chat_archive._get_conn()) as db, db:
        title = f"日记摘要 · {day}"
        db.execute("DELETE FROM l1_index WHERE route_key=? AND kind='dream_digest' AND title=?", (route, title))
        if ids:
            db.execute("""INSERT INTO l1_index
                (ts,date_str,route_key,kind,title,summary,start_msg_id,end_msg_id,msg_count,tags)
                VALUES (?,?,?,'dream_digest',?,?,?,?,?,'dream_digest,consolidation')""",
                (datetime.combine(day, time.max).timestamp(), day.isoformat(), route, title,
                 summary[:1200], ids[0], ids[-1], len(ids)))


def distill_day(date_str, push_to_self_memory=False, dry_run=False):
    day = date.fromisoformat(date_str)
    cfg = xc.config()
    owner = int(cfg.get("owner_qq") or 0)
    bot = int(cfg.get("bot_qq") or 0)
    route = f"private_{owner}"
    decisions, todos, ids, count = _collect(day, owner, route)
    report = dict(ok=True, distill_backend="local-rules", owner_extracted=len(ids),
                  group_threads_extracted=0, msg_count=count, decisions=decisions,
                  open_loops=todos, sync={"added": 0, "status": "disabled"})
    if dry_run:
        return report
    if owner and (xc.DATA / "chat_archive.db").exists():
        summary = "\n".join(label + "：" + " / ".join(items) for label, items in
                            (("决定和偏好", decisions), ("待办", todos)) if items)
        _update_index(day, route, summary, ids)
    if not ids:
        report["sync"]["status"] = "empty"
        return report
    if not (push_to_self_memory and cfg.get("enable_diary_sync") is True):
        return report
    if not cfg.get("enable_memory") or bot <= 0 or owner <= 0:
        raise ValueError("请先配置账号并开启独立记忆服务")
    scope = f"project:qq/{bot}/{route}"
    op = str(uuid.uuid5(uuid.NAMESPACE_URL, f"diary/{scope}/{day}/{summary}"))
    marker = xc.DATA / "diary" / "receipts" / (op + ".json")
    with state_lock(marker, timeout=30):
        if marker.exists():
            report["sync"]["status"] = "already_saved"
            return report
        result = bridge.request("/remember", dict(op_id=op, kind="events", scope=scope, scope_known=True,
            title=f"私聊摘要 {day}", summary=summary[:160], body=summary, importance=3,
            tags=["diary"], source_ref=f"diary:{day}"), timeout=16)
        if result.get("ingested") is not True:
            raise RuntimeError("记忆服务未确认写入")
        save_json(marker, {"day": day.isoformat(), "op_id": op})
        report["sync"] = {"added": 1, "status": "saved"}
    return report
