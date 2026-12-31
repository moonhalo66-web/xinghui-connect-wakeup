# -*- coding: utf-8 -*-
r"""
星辉提醒 & 每日早报守护 (reminder_daemon.py 2.0)
==============================================
1. 每 15 秒巡检 reminder 队列：
   - 发送前校验 NapCat 在线，避免开机未联网白白刷 fail；
   - 发送成功才 mark_sent（周期课表自动滚到下次）；失败按指数退避自动重试；
   - 延迟 10 分钟~4 小时内补发时自然加一句说明，超时 >6 小时优雅过期不半夜乱补早八提醒。
2. 每日 07:40~09:20 之间自动给主人发送一次清爽的《星辉今日早报》：
   - 本地实时天气 + 穿衣/带伞提醒
   - 今日全部课表/提醒清单
   - 昨晚梦境蒸馏留下的未完待办钩子（如有）
"""
from __future__ import annotations

import xh_config as xc

import datetime
import json
import os
import subprocess
import sys
import time

BASE = str(xc.ROOT)
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import proc_utils
import reminder

SPEAK = str(xc.CODE / "speak.py")
PY = sys.executable
LOG = os.path.join(BASE, "data", "reminder_daemon.log")
BRIEFING_STATE = os.path.join(BASE, "data", "briefing_state.json")
ACTIVE_BRAIN_CFG = os.path.join(BASE, "active_brain.json")
OWNER_QQ = int(xc.config().get("owner_qq") or 0)
WEATHER_GROUP_ID = int(xc.config().get("weather_group_id") or 0)


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n"
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def send(item: dict) -> tuple[bool, str]:
    now = time.time()
    delay_sec = now - float(item.get("ts") or now)
    # 超过 6 小时仍未发出（例如关机错过），不再突兀补发
    if delay_sec > 6 * 3600:
        log(f"reminder {item['id']} expired (delay={int(delay_sec)}s), skipping stale delivery")
        reminder.mark_retry(item["id"], reason="expired>6h", max_retries=0, now=now)
        return False, "expired"

    text = str(item.get("text") or "").strip()
    if delay_sec >= 600:
        mins = int(delay_sec // 60)
        text = f"（刚才刚连上网晚了约{mins}分钟，赶紧补提醒一声！）{text}"

    chat_type = item.get("chat_type", "private")
    args = [PY, SPEAK, "qq", chat_type, str(item["target"]), text, "--no-intercept"]
    if chat_type == "group" and item.get("at_all"):
        args += ["--at", "all"]
    if item.get("tts"):
        args.append("--tts")
    args += ["--emotion", "准点提醒主人的安排，元气又靠谱"]
    try:
        res = subprocess.run(args, capture_output=True, timeout=180, cwd=BASE)
        out = (res.stdout or b"").decode("utf-8", "ignore")
        err = (res.stderr or b"").decode("utf-8", "ignore")
        # --no-intercept 使用最终退出状态。语音回退成功也算已送达。
        ok = res.returncode == 0
        tail = (out.strip() or err.strip())[-120:]
        log(f"reminder {item['id']} -> {'ok' if ok else 'fail'} | {tail}")
        return ok, tail
    except Exception as exc:
        log(f"reminder {item['id']} exception: {exc}")
        return False, str(exc)


def _load_briefing_state() -> dict:
    try:
        if os.path.exists(BRIEFING_STATE):
            with open(BRIEFING_STATE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_briefing_state(st: dict) -> None:
    try:
        os.makedirs(os.path.dirname(BRIEFING_STATE), exist_ok=True)
        with open(BRIEFING_STATE, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def build_morning_briefing_text(now: datetime.datetime | None = None) -> str:
    """组装清爽口语化的星辉今日早报（零废话、纯信息+少女活力）。"""
    dt = now or datetime.datetime.now()
    weekday_zh = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")[dt.weekday()]
    lines = [f"主人早安！今天 {dt.strftime('%m月%d日')} {weekday_zh}，星辉牌早报速递来啦："]

    # 1. 本地实时天气
    try:
        import life_rhythm
        st = life_rhythm.get_life_state(now=dt)
        wc = st.get("weather_cache") or {}
        w_desc = wc.get("desc") or ""
        w_data = wc.get("data") or {}
        temp = w_data.get("temp")
        if temp is None and w_desc:
            import re as _re
            _m = _re.search(r"(-?\d+(?:\.\d+)?)\s*°?\s*C", w_desc, _re.I)
            if _m:
                temp = float(_m.group(1))
        tip = ""
        if "雨" in w_desc:
            tip = "，出门记得揣把伞别淋湿！"
        elif temp is not None and float(temp) <= 10:
            tip = "，今天有点冷记得多穿件外套！"
        elif temp is not None and float(temp) >= 28:
            tip = "，气温偏热记得多喝水！"
        if w_desc:
            lines.append(f"- 天气：本地 {w_desc}{tip}")
    except Exception:
        pass

    # 2. 今日课表/提醒
    sched = reminder.get_today_schedule(target=OWNER_QQ, now=dt.timestamp())
    if sched:
        lines.append(f"- 今日日程（共 {len(sched)} 项）：")
        for it in sched[:6]:
            hhmm = str(it.get("at_text") or "")[-5:]
            txt = str(it.get("text") or "").replace("主人", "").strip()
            lines.append(f"  · {hhmm} {txt[:48]}")
    else:
        lines.append("- 今日日程：提醒队列空空的，今天安排比较轻松自由~")

    # 3. 昨晚梦境蒸馏留下的未完小钩子
    try:
        yday = (dt - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        dpath = os.path.join(BASE, "data", "diary", f"digest_{yday}.json")
        if os.path.exists(dpath):
            with open(dpath, "r", encoding="utf-8") as f:
                dig = json.load(f)
            loops = dig.get("open_loops") or []
            if loops:
                lines.append("- 昨晚留的小钩子：" + str(loops[0])[:65])
    except Exception:
        pass

    return "\n".join(lines)


def maybe_send_morning_briefing(force: bool = False) -> bool:
    now = datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    hhmm = now.hour * 100 + now.minute
    if not OWNER_QQ or not (force or xc.config().get("enable_morning_briefing")):
        return False
    if not force and not (740 <= hhmm <= 920):
        return False
    st = _load_briefing_state()
    if not force and st.get("last_sent_date") == today:
        return False
    if not proc_utils.is_port_listening(xc.onebot_port()):
        return False

    text = build_morning_briefing_text(now)
    args = [
        PY, SPEAK, "qq", "private", str(OWNER_QQ), text,
        "--no-intercept",
        "--emotion", "元气满满给主人播报今天早安简报",
        "--mood", "2",
        "--mood-reason", "准时给主人送达每日早报",
    ]
    try:
        res = subprocess.run(args, capture_output=True, timeout=120, cwd=BASE)
        out = (res.stdout or b"").decode("utf-8", "ignore")
        # --no-intercept 使用最终退出状态。语音回退成功也算已送达。
        ok = res.returncode == 0
        log(f"morning_briefing -> {'ok' if ok else 'fail'} | {out.strip()[-100:]}")
        if ok:
            st["last_sent_date"] = today
            st["last_sent_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            _save_briefing_state(st)
        return ok
    except Exception as exc:
        log(f"morning_briefing exception: {exc}")
        return False


def _is_group_paused(group_id: int) -> bool:
    try:
        if os.path.exists(ACTIVE_BRAIN_CFG):
            with open(ACTIVE_BRAIN_CFG, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            paused = {int(g) for g in (cfg.get("paused_groups") or [])}
            return int(group_id) in paused
    except Exception:
        pass
    return False


def build_group_weather_text(now: datetime.datetime | None = None, force_refresh: bool = True) -> str:
    """生成天气订阅群每日清晨《本地》天气预报。"""
    import weather_service
    return weather_service.format_group_morning_weather(now=now, force_refresh=force_refresh)


def maybe_send_group_weather(force: bool = False) -> bool:
    """每日 07:35~08:30 自动给订阅群推送一次天气预报（暂停静音时跳过）。"""
    now = datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    hhmm = now.hour * 100 + now.minute
    if not force and not (735 <= hhmm <= 830):
        return False
    if not WEATHER_GROUP_ID or not xc.group_allowed(xc.config(), WEATHER_GROUP_ID) or not xc.weather_location()[2]:
        return False
    st = _load_briefing_state()
    if not force and st.get("group_weather_last_date") == today:
        return False
    if not proc_utils.is_port_listening(xc.onebot_port()):
        return False

    try:
        text = build_group_weather_text(now=now, force_refresh=True)
    except Exception as exc:
        log(f"group_weather fetch failed: {exc}")
        return False

    args = [
        PY, SPEAK, "qq", "group", str(WEATHER_GROUP_ID), text,
        "--no-intercept",
        "--emotion", "给天气订阅群大家播报今天天气预报",
    ]
    try:
        res = subprocess.run(args, capture_output=True, timeout=120, cwd=BASE)
        out = (res.stdout or b"").decode("utf-8", "ignore")
        ok = res.returncode == 0
        log(f"group_weather -> {'ok' if ok else 'fail'} | {out.strip()[-100:]}")
        if ok:
            st["group_weather_last_date"] = today
            st["group_weather_last_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            _save_briefing_state(st)
        return ok
    except Exception as exc:
        log(f"group_weather exception: {exc}")
        return False


def main() -> None:
    if "--briefing-preview" in sys.argv:
        print(build_morning_briefing_text())
        return
    if "--briefing-now" in sys.argv:
        print("briefing:", maybe_send_morning_briefing(force=True))
        return
    if "--group-weather-preview" in sys.argv:
        print(build_group_weather_text(force_refresh=True))
        return
    if "--group-weather-now" in sys.argv:
        print("group_weather:", maybe_send_group_weather(force=True))
        return

    log("reminder_daemon 2.0 started")
    last_prune = 0.0
    while True:
        try:
            if proc_utils.is_port_listening(xc.onebot_port()):
                for item in reminder.due():
                    ok, err = send(item)
                    if ok:
                        reminder.mark_sent(item["id"])
                    elif err != "expired":
                        reminder.mark_retry(item["id"], reason=err)
                maybe_send_morning_briefing(force=False)
                maybe_send_group_weather(force=False)
            now = time.time()
            if now - last_prune > 86400:
                reminder.prune(7)
                last_prune = now
        except Exception as exc:
            log(f"loop error: {exc}")
        time.sleep(15)


if __name__ == "__main__":
    main()
