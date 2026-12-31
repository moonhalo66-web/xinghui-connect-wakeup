# -*- coding: utf-8 -*-
r"""
星辉全能定时与周期课表提醒核心 (reminder.py 2.0)
================================================
- 完全向后兼容旧版 data/reminders.json；
- 新增周期提醒：none / daily / weekdays / weekly / monthly；
- 新增发送成功才标 done + 离线指数退避重试 (mark_retry)，彻底解决早晨 NapCat 刚启动时提醒丢失问题；
- 提供 get_today_schedule() / get_next_upcoming() / delete() 供早报、桌宠倒计时、星辉小屋控制台统一调用。
"""
from __future__ import annotations

import xh_config as xc

import calendar
import datetime
import json
from xinghui_io import save_json, state_lock
import os
import time

BASE = str(xc.ROOT)
STORE = os.path.join(BASE, "data", "reminders.json")
VALID_REPEATS = ("none", "daily", "weekdays", "weekly", "monthly")


def _load() -> list[dict]:
    try:
        with open(STORE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    if not isinstance(data, list) or not all(isinstance(i, dict) for i in data):
        raise ValueError("提醒文件格式错误，停止写入以保留原始数据")
    return data


def _save(items: list[dict]) -> None:
    save_json(STORE, items)


def parse_at(at: str) -> float | None:
    """支持 '2026-12-28 07:55'、'07:55'（今天稍后或明天）、'18:00:30'、'明天 08:00' 或时间戳。"""
    at = (at or "").strip()
    if not at:
        return None
    try:
        return float(at)
    except ValueError:
        pass

    day_offset = 0
    if at.startswith("明天"):
        day_offset = 1
        at = at[2:].strip()
    elif at.startswith("后天"):
        day_offset = 2
        at = at[2:].strip()

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%m-%d %H:%M"):
        try:
            t = time.strptime(at, fmt)
            year = t.tm_year if t.tm_year > 1900 else time.localtime().tm_year
            return time.mktime((year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, 0, 0, -1))
        except ValueError:
            continue

    if ":" in at and len(at) <= 8:
        parts = at.split(":")
        try:
            hh, mm = int(parts[0]), int(parts[1])
            ss = int(parts[2]) if len(parts) > 2 else 0
            now = time.localtime()
            ts = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, hh, mm, ss, 0, 0, -1)) + day_offset * 86400
            if day_offset == 0 and ts <= time.time():
                ts += 86400
            return ts
        except Exception:
            return None
    return None


def _advance_recurring_ts(ts: float, repeat: str, now: float) -> float:
    """将周期提醒推进到严格晚于 now 的下一次触发时间戳。"""
    dt = datetime.datetime.fromtimestamp(ts)
    now_dt = datetime.datetime.fromtimestamp(now)
    rep = (repeat or "none").strip().lower()

    for _ in range(400):
        if rep == "daily":
            dt = dt + datetime.timedelta(days=1)
        elif rep == "weekdays":
            dt = dt + datetime.timedelta(days=1)
            while dt.weekday() >= 5:
                dt = dt + datetime.timedelta(days=1)
        elif rep == "weekly":
            dt = dt + datetime.timedelta(days=7)
        elif rep == "monthly":
            y = dt.year + (dt.month // 12)
            m = (dt.month % 12) + 1
            max_d = calendar.monthrange(y, m)[1]
            dt = dt.replace(year=y, month=m, day=min(dt.day, max_d))
        else:
            break
        if dt > now_dt:
            break
    return dt.timestamp()


def add(
    text: str,
    at: str,
    target: int,
    chat_type: str = "private",
    tts: bool = False,
    at_all: bool = False,
    repeat: str = "none",
) -> dict | None:
    ts = parse_at(at)
    if not ts or ts <= time.time() - 60:
        return None
    rep = (repeat or "none").strip().lower()
    if rep not in VALID_REPEATS:
        rep = "none"
    with state_lock(STORE):
        items = _load()
        item_id = int(time.time() * 1000)
        existing_ids = {i.get("id") for i in items}
        while item_id in existing_ids:
            item_id += 1
        item = {
            "id": item_id,
            "ts": ts,
            "at_text": time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)),
            "text": text.strip(),
            "target": int(target),
            "chat_type": chat_type,
            "tts": bool(tts),
            "at_all": bool(at_all),
            "repeat": rep,
            "retry_count": 0,
            "created": time.time(),
        }
        items.append(item)
        _save(items)
        return item


def delete(item_id: int) -> bool:
    with state_lock(STORE):
        items = _load()
        kept = [i for i in items if int(i.get("id") or 0) != int(item_id)]
        if len(kept) == len(items):
            return False
        _save(kept)
        return True


def list_all(include_done: bool = True) -> list[dict]:
    items = _load()
    if not include_done:
        items = [i for i in items if not i.get("done")]
    items.sort(key=lambda x: float(x.get("ts") or 0))
    return items


def due(now: float | None = None) -> list[dict]:
    """返回当前到点且未达重试退避期的待发提醒（不提前标 done，由 mark_sent/mark_retry 落盘）。"""
    now = time.time() if now is None else now
    items = _load()
    hit = []
    for i in items:
        if i.get("done"):
            continue
        if float(i.get("ts") or 0) > now:
            continue
        next_retry = float(i.get("next_retry_ts") or 0)
        if next_retry > now:
            continue
        hit.append(i)
    return sorted(hit, key=lambda x: float(x.get("ts") or 0))


def mark_sent(item_id: int, now: float | None = None) -> None:
    now = time.time() if now is None else now
    with state_lock(STORE):
        items = _load()
        changed = False
        for i in items:
            if int(i.get("id") or 0) == int(item_id):
                changed = True
                rep = str(i.get("repeat") or "none").strip().lower()
                i["last_sent_at"] = now
                i["retry_count"] = 0
                i.pop("next_retry_ts", None)
                if rep in ("daily", "weekdays", "weekly", "monthly"):
                    next_ts = _advance_recurring_ts(float(i.get("ts") or now), rep, now)
                    i["ts"] = next_ts
                    i["at_text"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(next_ts))
                    i["done"] = False
                else:
                    i["done"] = True
                    i["done_at"] = now
                    i["sent"] = True
                break
        if changed:
            _save(items)


def mark_retry(item_id: int, reason: str = "", max_retries: int = 6, now: float | None = None) -> dict:
    """发送失败时记录指数退避重试；超过最大重试或过期太久则放弃并标记。"""
    now = time.time() if now is None else now
    backoffs = (45, 90, 180, 360, 600, 900)
    with state_lock(STORE):
        items = _load()
        res = {"gave_up": False, "retry_count": 0}
        for i in items:
            if int(i.get("id") or 0) == int(item_id):
                cnt = int(i.get("retry_count") or 0) + 1
                i["retry_count"] = cnt
                i["last_error"] = (reason or "")[:140]
                delay_age = now - float(i.get("ts") or now)
                if cnt > max_retries or delay_age > 6 * 3600:
                    rep = str(i.get("repeat") or "none").strip().lower()
                    if rep in ("daily", "weekdays", "weekly", "monthly"):
                        next_ts = _advance_recurring_ts(float(i.get("ts") or now), rep, now)
                        i["ts"] = next_ts
                        i["at_text"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(next_ts))
                        i["retry_count"] = 0
                        i.pop("next_retry_ts", None)
                    else:
                        i["done"] = True
                        i["done_at"] = now
                        i["expired"] = True
                    res["gave_up"] = True
                else:
                    wait = backoffs[min(cnt - 1, len(backoffs) - 1)]
                    i["next_retry_ts"] = now + wait
                res["retry_count"] = cnt
                break
        _save(items)
        return res


def get_today_schedule(target: int | None = None, now: float | None = None) -> list[dict]:
    """获取今天剩余（含今天全部未完成）的提醒列表，供早报与桌宠使用。"""
    dt = datetime.datetime.fromtimestamp(now if now is not None else time.time())
    day_prefix = dt.strftime("%Y-%m-%d")
    out = []
    for i in list_all(include_done=False):
        if target is not None and int(i.get("target") or 0) != int(target):
            continue
        at_str = str(i.get("at_text") or "")
        if at_str.startswith(day_prefix):
            out.append(i)
    return out


def get_next_upcoming(target: int = int(xc.config().get("owner_qq") or 0), within_hours: float = 48.0, now: float | None = None) -> dict | None:
    """获取指定目标最近一条即将到来的提醒（供桌面小挂件倒计时显示）。"""
    now_t = time.time() if now is None else now
    limit = now_t + within_hours * 3600.0
    for i in list_all(include_done=False):
        if int(i.get("target") or 0) != int(target):
            continue
        ts = float(i.get("ts") or 0)
        if now_t - 60 <= ts <= limit:
            return i
    return None


def prune(days: int = 7) -> int:
    cutoff = time.time() - days * 86400
    with state_lock(STORE):
        items = _load()
        keep = [
            i for i in items
            if (not i.get("done")) or float(i.get("ts") or 0) > cutoff
        ]
        removed = len(items) - len(keep)
        if removed:
            _save(keep)
        return removed
