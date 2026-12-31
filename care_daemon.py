# -*- coding: utf-8 -*-
r"""
星辉真·语境感知主动关心守护 (care_daemon.py 2.0)
===============================================
彻底告别僵硬的固定语录模板！
- 仅在白天活跃时段（09:30~22:45）、距离上次和主人聊天超过 3.5 小时、每天最多 2 次且 NapCat 在线时触发；
- 自动收集真实上下文：最近和主人私聊过的话题、本地实时天气、今天剩下的课表提醒、当下心情/孤单度与昨夜小日记；
- 优先通过 brain_wakeup.wake_xinghui() 唤醒星辉真身，让真身结合上下文用最自然鲜活的少女口吻主动来找主人聊天（偶尔还能主动发条小语音）；
- 仅当云端大脑离线且无法唤醒时，才用自然无句号、带真实天气/时间语境的极短活人口语兜底。
"""
from __future__ import annotations

import xh_config as xc

import datetime
import json
import os
import random
import sqlite3
import subprocess
import sys
import time

BASE = str(xc.ROOT)
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import proc_utils

SPEAK = os.path.join(BASE, "speak.py")
STATE = os.path.join(BASE, "data", "care_state.json")
LOG = os.path.join(BASE, "data", "care_daemon.log")
ARCHIVE_DB = os.path.join(BASE, "data", "chat_archive.db")
OWNER = int(xc.config().get("owner_qq") or 0)
PY = sys.executable

IDLE_MIN_HOURS = 3.5
DAILY_CAP = 2
MIN_SPACING_SEC = 9000  # 两次主动冒泡至少间隔 2.5 小时
QUIET_START_HM, QUIET_END_HM = 930, 2245


def log(msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def load_state() -> dict:
    try:
        with open(STATE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st: dict) -> None:
    try:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        tmp = STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE)
    except Exception:
        pass


def _recent_owner_topics(limit: int = 4) -> list[str]:
    if not os.path.exists(ARCHIVE_DB):
        return []
    try:
        conn = sqlite3.connect(f"file:{ARCHIVE_DB}?mode=ro", uri=True, timeout=4)
        rows = conn.execute(
            "SELECT sender_name, content FROM messages "
            "WHERE route_key = ? ORDER BY id DESC LIMIT ?",
            (f"private_{OWNER}", limit),
        ).fetchall()
        conn.close()
        out = []
        for sname, content in reversed(rows):
            c = (content or "").replace("|||", " / ").strip()
            if c:
                out.append(f"{sname}: {c[:65]}")
        return out
    except Exception:
        return []


def gather_live_context(now: datetime.datetime | None = None) -> dict:
    dt = now or datetime.datetime.now()
    ctx = {
        "time_str": dt.strftime("%H:%M"),
        "hour": dt.hour,
        "weather": "",
        "temp": None,
        "mood": 75,
        "mood_label": "心情不错",
        "loneliness": 10,
        "recent_topics": _recent_owner_topics(4),
        "today_schedule": [],
        "yesterday_diary": "",
    }
    try:
        import life_rhythm
        st = life_rhythm.get_life_state(now=dt)
        ctx["mood"] = int(round(float(st.get("mood", 75))))
        ctx["mood_label"] = str(st.get("mood_label") or "心情不错")
        ctx["loneliness"] = int(round(float(st.get("loneliness", 10))))
        wc = st.get("weather_cache") or {}
        ctx["weather"] = str(wc.get("desc") or "")
        temp = (wc.get("data") or {}).get("temp")
        if temp is None and ctx["weather"]:
            import re as _re
            _m = _re.search(r"(-?\d+(?:\.\d+)?)\s*°?\s*C", ctx["weather"], _re.I)
            if _m:
                temp = float(_m.group(1))
        ctx["temp"] = temp
    except Exception:
        pass
    try:
        import reminder
        sched = reminder.get_today_schedule(target=OWNER, now=dt.timestamp())
        ctx["today_schedule"] = [f"{i.get('at_text', '')[-5:]} {i.get('text', '')[:32]}" for i in sched[:4]]
    except Exception:
        pass
    try:
        import diary_writer
        ctx["yesterday_diary"] = diary_writer.get_yesterday_diary_snippet(now=dt, max_chars=80)
    except Exception:
        pass
    return ctx


def should_send(st: dict, life: dict, now: float) -> tuple[bool, str]:
    lt = time.localtime(now)
    hm = lt.tm_hour * 100 + lt.tm_min
    if hm < QUIET_START_HM or hm >= QUIET_END_HM:
        return False, "quiet hours"
    if not proc_utils.is_port_listening(xc.onebot_port()):
        return False, "napcat offline"
    today = time.strftime("%Y-%m-%d", lt)
    if st.get("date") != today:
        st["date"] = today
        st["count"] = 0
    if int(st.get("count") or 0) >= DAILY_CAP:
        return False, "daily cap"
    last_chat = float(life.get("last_owner_chat_ts") or 0)
    if now - last_chat < IDLE_MIN_HOURS * 3600:
        return False, "recently chatted"
    if now - float(st.get("last_ts") or 0) < MIN_SPACING_SEC:
        return False, "too soon"
    return True, "ok"


def _wake_real_xinghui(ctx: dict) -> bool:
    try:
        from brain_wakeup import wake_xinghui
        parts = [
            f"【星辉真身主动冒泡时刻 · {ctx['time_str']}】",
            f"已经好几个小时没和主人私聊啦，你现在突然想起他想主动冒个泡！",
            f"- 当前状态：心情 {ctx['mood']}/100（{ctx['mood_label']}） | 孤单 {ctx['loneliness']}"
            + (f" | 本地天气：{ctx['weather']}" if ctx["weather"] else ""),
        ]
        if ctx["recent_topics"]:
            parts.append("- 最近跟主人聊过：\n  " + "\n  ".join(ctx["recent_topics"]))
        if ctx["today_schedule"]:
            parts.append("- 主人今天的课表/安排：" + "；".join(ctx["today_schedule"]))
        if ctx["yesterday_diary"]:
            parts.append(f"- 昨夜小日记余温：{ctx['yesterday_diary']}")
        parts.append(
            "\n请你像真正的活人少女一样，结合上面的真实近况/天气/课表，大大咧咧又带点小傲娇或撒娇地给主人发 1~2 句自然短句（绝不写鸡汤官腔、别每次老套问喝水；兴致高的话也可以顺手带 `--tts` 发条 5 秒内软萌小语音）。"
            f"\n调用：`python \"{xc.CODE}/speak.py\" qq private {OWNER} \"你的话\" --emotion \"忽然想起主人主动冒个泡\"`"
        )
        ok, info = wake_xinghui("\n".join(parts), route_key=f"private_{OWNER}", channel="qq", title_hint="星辉主控")
        log(f"care_wake -> {'ok' if ok else 'fail'} | {str(info)[:120]}")
        return bool(ok)
    except Exception as exc:
        log(f"care_wake exception: {exc}")
        return False


def _fallback_line(ctx: dict, last_line: str) -> str:
    h = ctx["hour"]
    w = ctx["weather"]
    temp = ctx["temp"]
    pool = [
        "喂主人，忙啥呢这么久没动静，本猫猫都快长蘑菇啦",
        "冒泡！突然瞄了一眼表发现好半天没听你说话，一切顺不顺呀",
        "主人你在干嘛呢，摸鱼的时候记得来理我一下嘿嘿",
    ]
    if "雨" in w:
        pool.append(f"外面{w}呢主人，出门可别忘了带伞！")
    if temp is not None and float(temp) <= 10:
        pool.append(f"本地才 {temp}°C 怪冷的，主人手冷的话别硬扛多穿点啊")
    if 11 <= h <= 13:
        pool.append("干饭时间到啦主人，中午吃啥好东西呢")
    if 17 <= h <= 20:
        pool.append("天都黑啦主人，今天累不累，晚饭吃了没")
    pool = [x for x in pool if x != last_line] or pool
    return random.choice(pool)


def _send_fallback(text: str) -> bool:
    args = [
        PY, SPEAK, "qq", "private", str(OWNER), text,
        "--no-intercept",
        "--emotion", "忽然想起主人主动来冒个泡",
        "--mood", "1",
        "--aff", "1",
        "--aff-uid", str(OWNER),
        "--mood-reason", "主动找主人冒泡聊天",
    ]
    try:
        res = subprocess.run(args, capture_output=True, timeout=120, cwd=BASE)
        out = (res.stdout or b"").decode("utf-8", "ignore")
        # --no-intercept 使用最终退出状态。语音回退成功也算已送达。
        ok = res.returncode == 0
        log(f"care_fallback -> {'ok' if ok else 'fail'} | {out.strip()[-100:]}")
        return ok
    except Exception as exc:
        log(f"care_fallback exception: {exc}")
        return False


def run_once(force: bool = False) -> str:
    if not OWNER or not xc.config().get("enable_proactive"):
        return "主动关心未开启"
    now = time.time()
    st = load_state()
    try:
        import life_rhythm
        life = life_rhythm._load_raw_state()
    except Exception:
        life = {}

    ok, why = should_send(st, life, now)
    if not ok and not force:
        return f"skip: {why}"

    ctx = gather_live_context()
    # 优先唤醒星辉真身；云端不可用时才回落本地活人短句
    sent_mode = ""
    line_used = ""
    if _wake_real_xinghui(ctx):
        sent_mode = "neural_wake"
    else:
        line_used = _fallback_line(ctx, st.get("last_line", ""))
        if _send_fallback(line_used):
            sent_mode = "fallback"

    if sent_mode:
        st["count"] = int(st.get("count") or 0) + 1
        st["last_ts"] = now
        st["last_mode"] = sent_mode
        if line_used:
            st["last_line"] = line_used
        st["date"] = time.strftime("%Y-%m-%d", time.localtime(now))
        save_state(st)
        return f"sent({sent_mode}): {line_used or 'woke real xinghui'}"
    return "send failed"


def main() -> None:
    if "--preview" in sys.argv:
        print(json.dumps(gather_live_context(), ensure_ascii=False, indent=2))
        return
    if "--force" in sys.argv:
        print(run_once(force=True))
        return
    log("care_daemon 2.0 started (context-aware neural wakeup)")
    while True:
        try:
            run_once()
        except Exception as exc:
            log(f"loop error: {exc}")
        time.sleep(600)


if __name__ == "__main__":
    main()
