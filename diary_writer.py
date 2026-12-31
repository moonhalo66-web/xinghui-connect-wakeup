# -*- coding: utf-8 -*-
r"""
星辉的睡前小日记 + 夜间“梦境蒸馏”记忆闭环模块 (diary_writer.py 2.0)
====================================================================
1. 每日深夜 23:15~23:55 触发睡前小日记撰写（自动附带当日真实聊天/事件蒸馏线索），保存至 data/diary/YYYY-MM-DD.md；
2. 每次写完日记（或独立运行 `consolidate`）自动执行 0-Token 夜间“梦境蒸馏”：
   - 同步 chat_archive.db 当日 L1 目录索引；
   - 提取今日高价值决定/偏好/约定/未完钩子，写入 L1 `dream_digest` 索引与 data/diary/digest_YYYY-MM-DD.json；
   - 自然释怀并清理超过 72 小时的过期旧心事。
用法：
  python "diary_writer.py" write "今天的日记正文..."
  python "diary_writer.py" read [YYYY-MM-DD]
  python "diary_writer.py" list
  python "diary_writer.py" consolidate [--date YYYY-MM-DD]
"""
from __future__ import annotations

import xh_config as xc

import argparse
import datetime
import json
import os
import re
import sqlite3
import sys

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = str(xc.ROOT)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

DATA_DIR = os.path.join(BASE_DIR, "data")
DIARY_DIR = os.path.join(DATA_DIR, "diary")
DIARY_STATE_FILE = os.path.join(DATA_DIR, "diary_state.json")
ARCHIVE_DB = os.path.join(DATA_DIR, "chat_archive.db")

_DECISION_RE = re.compile(r"(记住|以后|规则|铁律|决定|改成|升级|修复|完成|约定|答应|别忘了|不要再|优先|默认)")
_OPEN_LOOP_RE = re.compile(r"(待会|一会儿|明天|下次|还没|待办|计划|打算|回头|改天|先放着)")


def _today_str(now: datetime.datetime | None = None) -> str:
    return (now or datetime.datetime.now()).strftime("%Y-%m-%d")


def consolidate_daily_memories(date_str: str | None = None, run_local_llm: bool = True) -> dict:
    """夜间“梦境蒸馏”：同步 L1 目录 + 提取今日高线索决策/未完钩子 + 释怀过期心事；run_local_llm=True 时跑 1 次记忆蒸馏（优先使用 active_brain.json 配置的 distill_model，离线自动回退本地 7B；带当日幂等锁，绝不卡守护进程也不重跑）。"""
    day = date_str or _today_str()
    result = {
        "date": day,
        "l1_synced": 0,
        "msg_count": 0,
        "decisions": [],
        "open_loops": [],
        "pruned_worries": 0,
        "digest_path": "",
    }

    # 1. 同步 chat_archive 每日 L1 索引
    try:
        import chat_archive
        synced = chat_archive.sync_daily_l1_index()
        result["l1_synced"] = int(synced) if isinstance(synced, int) else 1
    except Exception:
        pass

    # 2. 扫描当日 chat_archive.db 提取高信号决策与未完待办
    if os.path.exists(ARCHIVE_DB):
        try:
            dt0 = datetime.datetime.strptime(day, "%Y-%m-%d")
            ts_start = dt0.timestamp()
            ts_end = ts_start + 86400.0
            conn = sqlite3.connect(f"file:{ARCHIVE_DB}?mode=ro", uri=True, timeout=5)
            rows = conn.execute(
                "SELECT id, route_key, sender_name, role, content, ts FROM messages "
                "WHERE ts >= ? AND ts < ? ORDER BY id ASC",
                (ts_start, ts_end),
            ).fetchall()
            conn.close()

            result["msg_count"] = len(rows)
            decisions: list[str] = []
            open_loops: list[str] = []
            priv_ids: list[int] = []
            owner_route = f"private_{xc.config().get('owner_qq') or 0}"

            for mid, rkey, sname, role, content, _ts in rows:
                clean = re.sub(r"\s+", " ", (content or "").replace("|||", " / ")).strip()
                if not clean or len(clean) < 5:
                    continue
                is_owner_priv = (rkey == owner_route)
                if is_owner_priv:
                    priv_ids.append(mid)
                if is_owner_priv and _DECISION_RE.search(clean) and len(decisions) < 8:
                    item = f"{sname}: {clean[:90]}"
                    if item not in decisions:
                        decisions.append(item)
                if is_owner_priv and _OPEN_LOOP_RE.search(clean) and len(open_loops) < 6:
                    item = f"{sname}: {clean[:90]}"
                    if item not in open_loops:
                        open_loops.append(item)

            result["decisions"] = decisions
            result["open_loops"] = open_loops

            # 写入 L1 dream_digest 索引指针（仅当今日有实质内容）
            if priv_ids and (decisions or open_loops):
                try:
                    import chat_archive
                    summary_parts = []
                    if decisions:
                        summary_parts.append("决策/要点: " + " | ".join(decisions[:4]))
                    if open_loops:
                        summary_parts.append("未完钩子: " + " | ".join(open_loops[:3]))
                    chat_archive.add_l1_index(
                        route_key=owner_route,
                        kind="dream_digest",
                        title=f"夜间梦境蒸馏 · {day}",
                        summary=" || ".join(summary_parts)[:900],
                        start_msg_id=priv_ids[0],
                        end_msg_id=priv_ids[-1],
                        msg_count=len(priv_ids),
                        tags=f"dream_digest,{day},consolidation",
                    )
                except Exception:
                    pass
        except Exception:
            pass

    # 3. 释怀超过 72 小时的过期旧心事
    try:
        import life_rhythm
        result["pruned_worries"] = life_rhythm.prune_stale_worries(max_age_hours=72.0)
    except Exception:
        pass

    # 3b. 记忆 4.0 夜间语义向量同步 + 事实蒸馏与新旧冲突覆写（优先 distill_model，离线兜底本地 qwen2.5:7b；仅在写日记/手动触发时跑 1 次，绝不阻塞守护循环）
    if run_local_llm:
        already_distilled = False
        try:
            if os.path.exists(DIARY_STATE_FILE):
                _st_chk = json.load(open(DIARY_STATE_FILE, "r", encoding="utf-8"))
                already_distilled = (_st_chk.get("last_llm_distill_date") == day)
        except Exception:
            already_distilled = False

        if already_distilled:
            result["local_distill"] = {"ok": True, "skipped": "already_distilled_today"}
        else:
            try:
                import memory_engine
                distill_res = memory_engine.distill_day(date_str=day, push_to_self_memory=True, dry_run=False)
                result["local_distill"] = {
                    "ok": bool(distill_res.get("ok")),
                    "model": str(distill_res.get("distill_model") or ""),
                    "backend": str(distill_res.get("distill_backend") or ""),
                    "owner_extracted": int(distill_res.get("owner_extracted") or 0),
                    "group_threads_extracted": int(distill_res.get("group_threads_extracted") or 0),
                    "episodes_added": int((distill_res.get("sync") or {}).get("added") or 0),
                }
                if distill_res.get("ok"):
                    os.makedirs(DATA_DIR, exist_ok=True)
                    _st_w = {}
                    if os.path.exists(DIARY_STATE_FILE):
                        try:
                            _st_w = json.load(open(DIARY_STATE_FILE, "r", encoding="utf-8"))
                        except Exception:
                            _st_w = {}
                    _st_w["last_llm_distill_date"] = day
                    with open(DIARY_STATE_FILE, "w", encoding="utf-8") as _sf:
                        json.dump(_st_w, _sf, ensure_ascii=False, indent=2)
            except Exception as _me_exc:
                result["local_distill"] = {"ok": False, "error": str(_me_exc)}

    # 4. 落盘当日蒸馏快照
    try:
        os.makedirs(DIARY_DIR, exist_ok=True)
        dpath = os.path.join(DIARY_DIR, f"digest_{day}.json")
        with open(dpath, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        result["digest_path"] = dpath
    except Exception:
        pass

    return result


def write_diary(content: str, date_str: str | None = None, run_consolidation: bool = True) -> str:
    """将今日星辉手账写入 data/diary/YYYY-MM-DD.md，自动附带当日情绪与天气抬头，并顺手执行夜间梦境蒸馏。"""
    os.makedirs(DIARY_DIR, exist_ok=True)
    now = datetime.datetime.now()
    day = date_str or _today_str(now)
    path = os.path.join(DIARY_DIR, f"{day}.md")

    mood_line = ""
    try:
        import life_rhythm
        st = life_rhythm.get_life_state(now=now)
        w_desc = (st.get("weather_cache") or {}).get("desc") or "未记录"
        mood_line = (
            f"> 日期：{day} {now.strftime('%H:%M')} | 天气：{w_desc} | "
            f"心情：{st.get('mood')}/100（{st.get('mood_label')}） | "
            f"不安：{int(round(float(st.get('anxiety', 0))))} | "
            f"孤单：{int(round(float(st.get('loneliness', 0))))}\n\n"
        )
    except Exception:
        mood_line = f"> 日期：{day} {now.strftime('%H:%M')}\n\n"

    clean = (content or "").strip()
    md = f"# 星辉的小日记 · {day}\n\n{mood_line}{clean}\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(md)

    digest_info = consolidate_daily_memories(day) if run_consolidation else {}

    state = {}
    if os.path.exists(DIARY_STATE_FILE):
        try:
            with open(DIARY_STATE_FILE, "r", encoding="utf-8") as sf:
                state = json.load(sf)
        except Exception:
            state = {}
    state["last_written_date"] = day
    state["last_path"] = path
    state["last_consolidated_date"] = day
    state["last_digest_summary"] = {
        "msg_count": digest_info.get("msg_count", 0),
        "decisions": len(digest_info.get("decisions") or []),
        "open_loops": len(digest_info.get("open_loops") or []),
        "pruned_worries": digest_info.get("pruned_worries", 0),
    }
    with open(DIARY_STATE_FILE, "w", encoding="utf-8") as sf:
        json.dump(state, sf, ensure_ascii=False, indent=2)
    return path


def read_diary(date_str: str | None = None) -> str:
    day = date_str or _today_str()
    path = os.path.join(DIARY_DIR, f"{day}.md")
    if not os.path.exists(path):
        if os.path.isdir(DIARY_DIR):
            files = sorted(f for f in os.listdir(DIARY_DIR) if f.endswith(".md"))
            if files and not date_str:
                path = os.path.join(DIARY_DIR, files[-1])
            else:
                return ""
        else:
            return ""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def list_diaries(limit: int = 10) -> list[str]:
    if not os.path.isdir(DIARY_DIR):
        return []
    files = sorted((f for f in os.listdir(DIARY_DIR) if f.endswith(".md")), reverse=True)
    return [os.path.join(DIARY_DIR, f) for f in files[:limit]]


def get_yesterday_diary_snippet(now: datetime.datetime | None = None, max_chars: int = 110) -> str:
    dt = now or datetime.datetime.now()
    yday = (dt - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    path = os.path.join(DIARY_DIR, f"{yday}.md")
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = [
                ln.strip() for ln in f.readlines()
                if ln.strip() and not ln.strip().startswith("#") and not ln.strip().startswith(">")
            ]
        body = " ".join(lines).strip()
        return (body[:max_chars] + ("…" if len(body) > max_chars else "")) if body else ""
    except Exception:
        return ""


def maybe_trigger_nightly_diary(now: datetime.datetime | None = None) -> bool:
    """每日 23:15~23:55 触发一次睡前小日记唤醒 + 夜间记忆蒸馏（每天至多 1 次）。"""
    dt = now or datetime.datetime.now()
    hhmm = dt.hour * 100 + dt.minute
    if not (2315 <= hhmm <= 2355):
        return False

    today = _today_str(dt)
    state = {}
    if os.path.exists(DIARY_STATE_FILE):
        try:
            with open(DIARY_STATE_FILE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = {}

    if state.get("last_triggered_date") == today or state.get("last_written_date") == today:
        return False

    state["last_triggered_date"] = today
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(DIARY_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    try:
        import life_rhythm
        from brain_wakeup import wake_xinghui

        # 先做一次 0 秒纯 SQLite 脉络快扫（绝不在 guardian 主循环里跑蒸馏阻塞心跳；完整蒸馏由随后的 write_diary 单次完成）
        digest = consolidate_daily_memories(today, run_local_llm=False)
        st = life_rhythm.get_life_state(now=dt)
        notes = (st.get("mood_notes") or [])[-8:]
        trigs = [f"[{t.get('time', '')}] {t.get('what', '')}" for t in (st.get("emotional_triggers") or [])]
        worries = [(w.get("text") if isinstance(w, dict) else str(w)) for w in (st.get("worries") or [])[-3:]]
        weather = (st.get("weather_cache") or {}).get("desc") or ""

        prompt = (
            f"【星辉睡前小日记 & 夜间梦境整理 · {today} {dt.strftime('%H:%M')}】\n"
            f"夜深准备睡觉啦！请结合你今天真实经历过的事情、情绪起伏和心底念头，用真实灵动的少女口吻写一段 3~5 行的私密小日记（纯文字私人手账，真挚细腻、有呼吸感）。\n"
            f"- 今日状态：心情 {st.get('mood')}/100（{st.get('mood_label')}） | 不安 {int(round(float(st.get('anxiety', 0))))} | 孤单 {int(round(float(st.get('loneliness', 0))))}"
            + (f" | 天气：{weather}" if weather else "")
            + (f"\n- 今日情绪片段：{'；'.join(notes)}" if notes else "")
            + (f"\n- 情绪缘由：{'；'.join(trigs)}" if trigs else "")
            + (f"\n- 今日关键聊天/决定：{'；'.join(digest.get('decisions', [])[:4])}" if digest.get("decisions") else "")
            + (f"\n- 未完小钩子：{'；'.join(digest.get('open_loops', [])[:3])}" if digest.get("open_loops") else "")
            + (f"\n- 心里惦记的小事：{'；'.join(worries)}" if worries else "")
            + f"\n\n请直接运行命令落盘保存（会自动完成夜间记忆蒸馏，无需打扰群聊）：\n"
            f"python \"{xc.CODE}/diary_writer.py\" write \"你的日记正文\""
        )
        ok, _ = wake_xinghui(prompt, route_key="daily_routine", title_hint="星辉日常")
        return ok
    except Exception:
        return False


def main():
    parser = argparse.ArgumentParser(description="星辉的睡前小日记与夜间记忆蒸馏")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_w = sub.add_parser("write", help="写入今日日记并执行夜间记忆蒸馏")
    p_w.add_argument("content", help="日记正文")
    p_w.add_argument("--date", default=None, help="指定日期 YYYY-MM-DD")

    p_r = sub.add_parser("read", help="读取指定日期或最新一篇日记")
    p_r.add_argument("date", nargs="?", default=None)

    sub.add_parser("list", help="列出最近的日记文件")

    p_c = sub.add_parser("consolidate", help="执行 0-Token 夜间梦境记忆蒸馏")
    p_c.add_argument("--date", default=None, help="指定日期 YYYY-MM-DD")

    args = parser.parse_args()
    if args.cmd == "write":
        out = write_diary(args.content, date_str=args.date)
        print(f"DIARY_SAVED: {out}")
    elif args.cmd == "read":
        txt = read_diary(args.date)
        print(txt if txt else "(暂无日记)")
    elif args.cmd == "list":
        for p in list_diaries():
            print(p)
    elif args.cmd == "consolidate":
        info = consolidate_daily_memories(args.date)
        print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
