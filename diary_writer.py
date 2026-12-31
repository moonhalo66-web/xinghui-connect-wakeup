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
from xinghui_io import save_json, state_lock
import sys

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = str(xc.ROOT)

DATA_DIR = os.path.join(BASE_DIR, "data")
DIARY_DIR = os.path.join(DATA_DIR, "diary")
DIARY_STATE_FILE = os.path.join(DATA_DIR, "diary_state.json")


def _today_str(now: datetime.datetime | None = None) -> str:
    return (now or datetime.datetime.now()).strftime("%Y-%m-%d")


def consolidate_daily_memories(date_str: str | None = None, run_local_llm: bool = True) -> dict:
    """按天汇总本地归档。保留旧调用参数，外部记忆同步另需显式开启。"""
    day = datetime.date.fromisoformat(date_str or _today_str()).isoformat()
    path = os.path.join(DIARY_DIR, f"digest_{day}.json")
    result = dict(date=day, msg_count=0, decisions=[], open_loops=[], digest_path=path,
                  l1_synced=0, pruned_worries=0)
    with state_lock(path, timeout=35):
        try:
            import chat_archive
            import memory_engine
            import life_rhythm
            synced = chat_archive.sync_daily_l1_index()
            result["l1_synced"] = int(synced or 0)
            result["pruned_worries"] = life_rhythm.prune_stale_worries(max_age_hours=72.0)
            info = memory_engine.distill_day(day, push_to_self_memory=run_local_llm)
            for name in ("msg_count", "decisions", "open_loops"):
                result[name] = info.pop(name)
            result["local_distill"] = info
        except Exception as exc:
            result["local_distill"] = {"ok": False, "error": type(exc).__name__,
                                      "hint": "请检查归档、日记目录与可选记忆服务，再重新执行 consolidate"}
        save_json(path, result)
    return result


def write_diary(content: str, date_str: str | None = None, run_consolidation: bool = True) -> str:
    """将今日星辉手账写入 data/diary/YYYY-MM-DD.md，自动附带当日情绪与天气抬头，并顺手执行夜间梦境蒸馏。"""
    os.makedirs(DIARY_DIR, exist_ok=True)
    now = datetime.datetime.now()
    day = datetime.date.fromisoformat(date_str or _today_str(now)).isoformat()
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
    if run_consolidation and digest_info["local_distill"]["ok"]:
        state["last_consolidated_date"] = day
    state["last_digest_summary"] = {
        "msg_count": digest_info.get("msg_count", 0),
        "decisions": len(digest_info.get("decisions") or []),
        "open_loops": len(digest_info.get("open_loops") or []),
        "pruned_worries": digest_info.get("pruned_worries", 0),
    }
    save_json(DIARY_STATE_FILE, state)
    if run_consolidation and not digest_info["local_distill"]["ok"]:
        raise RuntimeError("日记已保存，摘要整理失败，请查看当日 digest 并重试")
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
        if not info["local_distill"]["ok"]:
            sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        sys.exit(f"未能完成日记操作，{exc}")
