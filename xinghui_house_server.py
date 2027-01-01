# -*- coding: utf-8 -*-
r"""
星辉的专属小屋 · 极轻量本地只读 Web 服务 (xinghui_house_server.py)
- 绑定 127.0.0.1:8108（独立空闲端口，绝不干扰 :8100 QQ 机器人服务）
- 纯 Python 标准库 ThreadingHTTPServer，0 第三方前端构建，0 外部网络请求，0 写入 C 盘
- 实时只读 data\ 下的 life_state.json、diary/*.md、qzone 状态与进程守护状态
"""
from __future__ import annotations

import xh_config as xc

import datetime
import json
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

if sys.platform == "win32":
    try:
        if sys.stdout:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if sys.stderr:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = str(xc.ROOT)
DATA_DIR = os.path.join(BASE_DIR, "data")
WEB_DIR = str(xc.CODE / "house_web")
DIARY_DIR = os.path.join(DATA_DIR, "diary")
LIFE_STATE_FILE = os.path.join(DATA_DIR, "life_state.json")
GROUP_MEMBERS_FILE = os.path.join(DATA_DIR, "group_members.json")
QZONE_DAILY_FILE = os.path.join(DATA_DIR, "qzone_daily_state.json")
QZONE_WATCH_FILE = os.path.join(DATA_DIR, "qzone_owner_watch.json")
DIARY_STATE_FILE = os.path.join(DATA_DIR, "diary_state.json")
AVATAR_CACHE_DIR = os.path.join(DATA_DIR, "avatar_cache")
AVATAR_CACHE_TTL_SEC = 86400.0
AVATAR_CANDIDATES = [
    str(xc.ROOT / "avatar.png"),
    str(xc.ROOT / "avatar.jpg"),
]
PORT = 8108
WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_pet_check_cache = {"ts": 0.0, "alive": False}


def _read_json(path: str) -> dict:
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def _is_port_open(port: int) -> bool:
    try:
        import proc_utils
        return proc_utils.is_port_listening(port)
    except Exception:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.35)
        try:
            return s.connect_ex(("127.0.0.1", port)) == 0
        except Exception:
            return False
        finally:
            s.close()


def _is_pet_running() -> bool:
    now = time.time()
    if now - _pet_check_cache["ts"] < 10.0:
        return bool(_pet_check_cache["alive"])
    alive = False
    try:
        import proc_utils
        alive = proc_utils.is_process_running("xinghui_pet.py")
    except Exception:
        alive = False
    _pet_check_cache["ts"] = now
    _pet_check_cache["alive"] = alive
    return alive


def _build_energy_info(st: dict, now: datetime.datetime) -> dict:
    """只读计算当前实时精力、动态上限、回血速率与近期消耗事件（不修改磁盘）。"""
    hour = now.hour
    now_ts = now.timestamp()
    mood = float(st.get("mood", 75.0))
    anxiety = float(st.get("anxiety", 18.0))
    loneliness = float(st.get("loneliness", 15.0))
    is_sensitive = bool(st.get("is_sensitive_day", False))

    try:
        import life_rhythm
        cap, base_cap, cap_reason = life_rhythm.compute_energy_cap(st, now=now)
    except Exception:
        base_cap = 60 if (hour >= 23 or hour < 7) else (90 if 12 <= hour < 14 else 100)
        cap = int(st.get("energy_cap") or base_cap)
        cap_reason = ""

    base_rate = 0.75 if (hour < 7 or 12 <= hour < 14) else 0.45
    mult = 1.0
    if mood >= 80.0 and anxiety < 30.0:
        mult *= 1.25
    elif mood < 55.0 or anxiety >= 55.0:
        mult *= 0.65
    if is_sensitive:
        mult *= 0.85
    rate_per_min = round(base_rate * mult, 2)

    energy_f = float(st.get("energy", 85.0))
    last_ts = float(st.get("energy_updated_ts", now_ts))
    elapsed_min = min(240.0, max(0.0, (now_ts - last_ts) / 60.0))
    if elapsed_min > 0.0:
        if energy_f < cap:
            energy_f = min(float(cap), energy_f + elapsed_min * rate_per_min)
        elif energy_f > cap:
            energy_f = max(float(cap), min(float(cap + 8), energy_f - elapsed_min * 0.6))

    energy = int(round(max(0.0, energy_f)))
    ratio = energy / max(1, cap)
    pct = max(0, min(100, int(round(ratio * 100))))

    if ratio >= 0.80:
        e_label, e_tone = "元气充沛", "high"
    elif ratio >= 0.55:
        e_label, e_tone = "状态还行", "good"
    elif ratio >= 0.35:
        e_label, e_tone = "有点小累", "mid"
    elif ratio >= 0.18:
        e_label, e_tone = "精力见底", "low"
    else:
        e_label, e_tone = "彻底没电", "empty"

    if energy >= cap:
        rate_mode = "已满电"
    elif hour < 7:
        rate_mode = "深夜睡眠快充"
    elif 12 <= hour < 14:
        rate_mode = "午休快充"
    elif mult > 1.05:
        rate_mode = "好心情加速回血"
    elif mult < 0.85:
        rate_mode = "低落慢速回血"
    else:
        rate_mode = "常规平滑回血"

    if energy >= cap:
        desc = f"{e_label}，电量已满" + (f"（{cap_reason}，上限 {cap}）" if cap_reason else "")
    else:
        need_min = max(1, int(round((cap - energy_f) / max(0.1, rate_per_min))))
        desc = f"{e_label} · {rate_mode} (+{rate_per_min}/分，约 {need_min} 分满电)"

    raw_events = st.get("recent_energy_events") or []
    events = []
    for e in reversed(raw_events):
        if not isinstance(e, dict):
            continue
        ts = float(e.get("ts", 0.0))
        if ts > 0 and (now_ts - ts) > 6 * 3600:
            continue
        t_str = datetime.datetime.fromtimestamp(ts).strftime("%H:%M") if ts > 0 else ""
        events.append({
            "time": t_str,
            "action": str(e.get("action") or ""),
            "label": str(e.get("label") or "干活"),
            "cost": int(e.get("cost", 0)),
        })

    cost_table = [
        {"key": "voice", "label": "发语音", "cost": 5},
        {"key": "video_watch", "label": "看视频", "cost": 8},
        {"key": "paint", "label": "作画生图", "cost": 14},
        {"key": "sing", "label": "唱歌翻唱", "cost": 16},
        {"key": "gif", "label": "做动图", "cost": 18},
        {"key": "video_gen", "label": "做视频", "cost": 22},
    ]

    return {
        "value": energy,
        "cap": cap,
        "base_cap": base_cap,
        "percent": pct,
        "label": e_label,
        "tone": e_tone,
        "cap_reason": cap_reason,
        "rate_per_min": rate_per_min,
        "rate_mode": rate_mode,
        "desc": desc,
        "recent_events": events[:8],
        "cost_table": cost_table,
    }


def _build_bubble_quote(st: dict, energy_info: dict | None = None) -> str:
    mood = int(round(float(st.get("mood", 75))))
    anx = int(round(float(st.get("anxiety", 15))))
    lone = int(round(float(st.get("loneliness", 10))))
    label = (st.get("mood_label") or "").strip()
    triggers = st.get("emotional_triggers") or []
    now_ts = time.time()
    if energy_info and energy_info.get("percent", 100) < 25:
        return "呜…今天电量快见底啦，想窝在角落打个小盹回回血。"
    if triggers:
        last_t = triggers[-1]
        if isinstance(last_t, dict) and (now_ts - float(last_t.get("ts", 0))) < 3 * 3600:
            what = (last_t.get("what") or "").strip()
            if what:
                return f"「{what}」"
    if anx >= 55:
        return "心里有点乱糟糟的，想安安静静窝一会儿。"
    if lone >= 48:
        return "刚才一个人发了会儿呆，突然有点想找人说说话。"
    if mood >= 85:
        return f"今天状态超不错，此刻正处于「{label or '元气满满'}」模式。"
    if mood < 50:
        return "今天莫名有点低气压，慢吞吞歇一会儿就好。"
    return f"此刻心境是「{label or '平平淡淡'}」，一切都安安静静的。"


def _build_vital_desc(mood: int, anx: int, lone: int) -> dict:
    if mood >= 85:
        m_desc = "轻快舒展，元气充足"
    elif mood >= 68:
        m_desc = "平稳愉悦，心态松弛"
    elif mood >= 50:
        m_desc = "微微倦怠，节奏放缓"
    else:
        m_desc = "低气压沉淀中，需要温柔陪伴"

    if anx >= 55:
        a_desc = "思绪偏紧，隐约装着小担心"
    elif anx >= 35:
        a_desc = "心底泛起一丝轻柔涟漪"
    else:
        a_desc = "心神安定，呼吸平稳"

    if lone >= 50:
        l_desc = "安静了挺久，悄悄期待搭话"
    elif lone >= 25:
        l_desc = "有一点点发呆时的清冷感"
    else:
        l_desc = "陪伴充盈，暖意在线"

    return {"mood": m_desc, "anxiety": a_desc, "loneliness": l_desc}


def build_state_payload() -> dict:
    st = _read_json(LIFE_STATE_FILE)
    now = datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")

    # 跨天早晨首次打开小屋时，自动触发一次生命节律切日衔接（生成今日基线与睡醒回响）
    if st.get("date") != today:
        try:
            import life_rhythm
            st = life_rhythm.get_life_state(now=now)
        except Exception:
            pass

    mood = int(round(float(st.get("mood", 75))))
    anx = int(round(float(st.get("anxiety", 15))))
    lone = int(round(float(st.get("loneliness", 10))))
    energy_detail = _build_energy_info(st, now)
    energy = energy_detail["value"]
    label = (st.get("mood_label") or "元气满满").strip()
    weather = st.get("weather_cache") or {}

    return {
        "updated_at": now.strftime("%H:%M:%S"),
        "date": today,
        "weekday": WEEKDAYS_ZH[now.weekday()],
        "phase": st.get("last_phase") or "日常节律",
        "mood": mood,
        "mood_label": label,
        "anxiety": anx,
        "loneliness": lone,
        "energy": energy,
        "energy_cap": energy_detail["cap"],
        "energy_detail": energy_detail,
        "bubble_quote": _build_bubble_quote(st, energy_detail),
        "vital_desc": _build_vital_desc(mood, anx, lone),
        "weather": {
            "desc": weather.get("desc") or "",
            "kind": weather.get("kind") or "",
            "city": "本地",
        },
        "greetings": {
            "morning_done": (st.get("last_morning_greet_date") == today),
            "night_done": (st.get("last_night_greet_date") == today),
        },
        "overnight_echo": st.get("overnight_echo") or "",
        "worries": [
            (w if isinstance(w, dict) else {"date": "", "text": str(w)})
            for w in (st.get("worries") or [])[-5:]
        ],
        "services": {
            "guardian": _is_port_open(8109),
            "qq_bot": _is_port_open(xc.config().get("qq_webhook_port", 8080)),
            "pet": _is_pet_running(),
        },
    }


def build_diaries_payload() -> dict:
    items = []
    if os.path.isdir(DIARY_DIR):
        files = sorted((f for f in os.listdir(DIARY_DIR) if f.endswith(".md")), reverse=True)
        for fn in files[:60]:
            fp = os.path.join(DIARY_DIR, fn)
            date_str = fn[:-3]
            weekday = ""
            pretty_date = date_str
            try:
                dt = datetime.datetime.strptime(date_str, "%Y-%m-%d")
                weekday = WEEKDAYS_ZH[dt.weekday()]
                pretty_date = f"{dt.month}月{dt.day}日"
            except Exception:
                pass
            try:
                raw = open(fp, "r", encoding="utf-8", errors="replace").read()
            except Exception:
                continue
            lines = raw.splitlines()
            meta_line = ""
            body_lines = []
            for ln in lines:
                s = ln.strip()
                if s.startswith("# "):
                    continue
                if s.startswith("> ") and not meta_line:
                    meta_line = s[2:].strip()
                    continue
                body_lines.append(ln)
            body_text = "\n".join(body_lines).strip()
            preview = " ".join(l.strip() for l in body_lines if l.strip())[:48]
            items.append({
                "date": date_str,
                "pretty_date": pretty_date,
                "weekday": weekday,
                "meta": meta_line,
                "preview": preview,
                "markdown": raw,
                "body": body_text,
            })
    return {"diaries": items, "count": len(items)}


def build_footprints_payload() -> dict:
    st = _read_json(LIFE_STATE_FILE)
    qz_daily = _read_json(QZONE_DAILY_FILE)
    qz_watch = _read_json(QZONE_WATCH_FILE)

    def _fmt_ts(ts_val) -> str:
        try:
            t = float(ts_val or 0.0)
            if t <= 0:
                return ""
            return datetime.datetime.fromtimestamp(t).strftime("%m-%d %H:%M")
        except Exception:
            return ""

    notes = list(reversed(st.get("mood_notes") or []))[:15]
    triggers = list(reversed(st.get("emotional_triggers") or []))[:5]

    # 解析今日心情波动时间序列，供前端纯 SVG 渲染极简心情折线（0 Token）
    import re
    mood_curve = []
    for raw_note in (st.get("mood_notes") or []):
        tm = re.search(r"\[(\d{2}:\d{2})\]", raw_note)
        mv = re.search(r"(?:->\s*(?:心情)?|初始心情\s*)(\d{1,3})/100", raw_note)
        if tm and mv:
            mood_curve.append({
                "time": tm.group(1),
                "mood": max(0, min(100, int(mv.group(1)))),
                "note": raw_note,
            })

    now = datetime.datetime.now()
    energy_detail = _build_energy_info(st, now)

    return {
        "qzone_daily": {
            "last_posted_date": qz_daily.get("last_posted_date") or "",
            "plan_date": qz_daily.get("plan_date") or "",
            "plan_time": (
                f"{int(qz_daily['target_hour']):02d}:{int(qz_daily['target_minute']):02d}"
                if "target_hour" in qz_daily and "target_minute" in qz_daily
                else ""
            ),
        },
        "qzone_watch": {
            "last_check": _fmt_ts(qz_watch.get("last_check_ts")),
            "next_check": _fmt_ts(qz_watch.get("next_check_ts")),
            "last_seen_preview": qz_watch.get("last_seen_preview") or "",
        },
        "energy_detail": energy_detail,
        "triggers": triggers,
        "mood_notes": notes,
        "mood_curve": mood_curve,
    }


def _affinity_tier(score: int) -> tuple[str, str, str]:
    """返回 (档位名, 视觉色调 tone, 默认手账短评)。"""
    if score >= 75:
        return "超喜欢", "warm", "聊起来特别投缘，是会忍不住偏心的人。"
    if score >= 58:
        return "挺顺眼", "liked", "相处起来挺舒服的，有事喊我基本都会帮。"
    if score >= 45:
        return "普通群友", "neutral", "平时一起水群吃瓜的小伙伴，看心情搭话。"
    if score >= 32:
        return "有点嫌弃", "cool", "偶尔会惹我嘴硬炸毛，得顺毛哄一哄才给台阶。"
    return "小黑本", "warn", "哼，这家伙已经悄悄记进本猫猫的小黑本啦。"


_NAPCAT_API = xc.onebot_url()
_PREFERRED_GROUPS = tuple(xc.config().get("allowed_groups", []))
_OWNER = int(xc.config().get("owner_qq") or 0)
_NICK_SYNC_LOCK = threading.Lock()
_NICK_SYNC_LAST_TS = 0.0
_NICK_SYNC_TTL_SEC = 300.0
_AVATAR_CACHE_VER = int(time.time())
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _clear_avatar_cache() -> int:
    """清空本地 QQ 头像磁盘缓存并递增前端缓存版本号，强制刷新所有头像。"""
    global _AVATAR_CACHE_VER
    cleared = 0
    try:
        if os.path.isdir(AVATAR_CACHE_DIR):
            for fn in os.listdir(AVATAR_CACHE_DIR):
                if fn.endswith(".img"):
                    try:
                        os.remove(os.path.join(AVATAR_CACHE_DIR, fn))
                        cleared += 1
                    except Exception:
                        pass
    except Exception:
        pass
    _AVATAR_CACHE_VER = max(_AVATAR_CACHE_VER + 1, int(time.time()))
    return cleared


def _detect_image_ctype(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"GIF8"):
        return "image/gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _get_qq_avatar_bytes(uid: str, force_refresh: bool = False) -> tuple[bytes, str]:
    """拉取并本地缓存（D 盘 data/avatar_cache/，24h 有效）指定 QQ 号的真实头像。"""
    os.makedirs(AVATAR_CACHE_DIR, exist_ok=True)
    cache_path = os.path.join(AVATAR_CACHE_DIR, f"{uid}.img")
    if not force_refresh:
        try:
            if os.path.isfile(cache_path):
                age = time.time() - os.path.getmtime(cache_path)
                if age < AVATAR_CACHE_TTL_SEC and os.path.getsize(cache_path) > 100:
                    with open(cache_path, "rb") as f:
                        data = f.read()
                    return data, _detect_image_ctype(data)
        except Exception:
            pass

    url = f"https://q1.qlogo.cn/g?b=qq&nk={uid}&s=100"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"})
    data = b""
    for opener in (_NO_PROXY_OPENER, urllib.request.build_opener()):
        try:
            with opener.open(req, timeout=4.0) as resp:
                chunk = resp.read()
                if chunk and len(chunk) > 100:
                    data = chunk
                    break
        except Exception:
            continue

    if data:
        try:
            tmp = f"{cache_path}.{os.getpid()}.tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, cache_path)
        except Exception:
            pass
        return data, _detect_image_ctype(data)

    # 网络不可达时退回旧缓存
    try:
        if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 100:
            with open(cache_path, "rb") as f:
                old = f.read()
            return old, _detect_image_ctype(old)
    except Exception:
        pass
    return b"", "image/jpeg"


def _napcat_post(endpoint: str, payload: dict | None = None, timeout: float = 2.5) -> dict:
    try:
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{_NAPCAT_API}/{endpoint.lstrip('/')}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _sync_member_nicknames_from_napcat(force: bool = False) -> dict:
    """0 Token 同步 QQ 最新群名片/昵称到 group_members.json（5 分钟节流，或手动强制刷新）。"""
    global _NICK_SYNC_LAST_TS
    now_ts = time.time()
    if not force and (now_ts - _NICK_SYNC_LAST_TS) < _NICK_SYNC_TTL_SEC:
        return {"synced": False, "updated": 0}

    with _NICK_SYNC_LOCK:
        now_ts = time.time()
        if not force and (now_ts - _NICK_SYNC_LAST_TS) < _NICK_SYNC_TTL_SEC:
            return {"synced": False, "updated": 0}
        _NICK_SYNC_LAST_TS = now_ts
        avatars_cleared = _clear_avatar_cache() if force else 0

        raw = _read_json(GROUP_MEMBERS_FILE)
        if not isinstance(raw, dict) or not raw:
            return {"synced": False, "updated": 0}

        g_res = _napcat_post("get_group_list", {}, timeout=2.5)
        groups = g_res.get("data") or []
        if not isinstance(groups, list) or not groups:
            return {"synced": False, "updated": 0}

        # 优先扫描常驻主群，再扫其他群；保留每个人在主群的群名片优先于裸昵称
        pref_rank = {gid: idx for idx, gid in enumerate(_PREFERRED_GROUPS)}
        ordered_gids = sorted(
            [int(g["group_id"]) for g in groups if isinstance(g, dict) and g.get("group_id")],
            key=lambda gid: pref_rank.get(gid, 999),
        )

        live_names: dict[str, str] = {}
        has_card: set[str] = set()
        for gid in ordered_gids:
            m_res = _napcat_post("get_group_member_list", {"group_id": gid, "no_cache": bool(force)}, timeout=3.0)
            m_list = m_res.get("data") or []
            if not isinstance(m_list, list):
                continue
            for m in m_list:
                if not isinstance(m, dict):
                    continue
                uid = str(m.get("user_id") or "")
                if not uid or uid not in raw:
                    continue
                card = (m.get("card") or "").strip()
                nick = (m.get("nickname") or "").strip()
                best = card or nick
                if not best:
                    continue
                if uid not in live_names:
                    live_names[uid] = best
                    if card:
                        has_card.add(uid)
                elif card and uid not in has_card:
                    live_names[uid] = card
                    has_card.add(uid)

        # 对不在任何当前群里（如已退群或私聊）但记录在册的 QQ，尝试 get_stranger_info 补齐
        missing_uids = [u for u in raw.keys() if u != str(_OWNER) and u not in live_names]
        for uid in missing_uids[:15]:
            try:
                uid_int = int(uid)
            except Exception:
                continue
            s_res = _napcat_post("get_stranger_info", {"user_id": uid_int, "no_cache": bool(force)}, timeout=2.0)
            s_data = s_res.get("data") or {}
            if isinstance(s_data, dict):
                snick = (s_data.get("nickname") or "").strip()
                if snick:
                    live_names[uid] = snick

        updated_list = []
        for uid, new_name in live_names.items():
            entry = raw.get(uid)
            if not isinstance(entry, dict):
                continue
            old_name = (entry.get("nickname") or "").strip()
            if new_name and new_name != old_name:
                entry["nickname"] = new_name
                updated_list.append((uid, old_name, new_name))

        if updated_list:
            try:
                tmp_path = GROUP_MEMBERS_FILE + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(raw, f, ensure_ascii=False, indent=2)
                os.replace(tmp_path, GROUP_MEMBERS_FILE)
            except Exception:
                pass

        return {
            "synced": True,
            "updated": len(updated_list),
            "avatars_cleared": avatars_cleared,
            "avatar_ver": _AVATAR_CACHE_VER,
            "synced_at": datetime.datetime.now().strftime("%H:%M:%S"),
        }


def build_affinity_payload(force_sync: bool = False) -> dict:
    sync_info = _sync_member_nicknames_from_napcat(force=force_sync)
    raw = _read_json(GROUP_MEMBERS_FILE)
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    members = []
    today_changed_count = 0

    for uid, info in raw.items():
        if not isinstance(info, dict):
            continue
        if str(uid) == str(_OWNER):
            continue
        score = int(info.get("affinity", 50))
        aff_date = str(info.get("aff_date") or "")
        is_today = (aff_date == today)
        today_delta = int(info.get("aff_today_delta", 0)) if is_today else 0
        if is_today and today_delta != 0:
            today_changed_count += 1
        tier, tone, default_note = _affinity_tier(score)
        nick = (info.get("nickname") or "").strip() or f"群友 {uid}"
        traits = (info.get("traits") or "").strip()
        interactions = int(info.get("interactions", 0))
        stage = str(info.get("stage") or "").strip() or (
            "群里老铁" if interactions >= 50 else
            "老熟人" if interactions >= 20 else
            "熟络" if interactions >= 8 else
            "眼熟" if interactions >= 3 else "初识"
        )
        members.append({
            "uid": str(uid),
            "nickname": nick,
            "affinity": max(0, min(100, score)),
            "today_delta": today_delta,
            "aff_date": aff_date,
            "is_today": is_today,
            "traits": traits,
            "interactions": interactions,
            "stage": stage,
            "is_ai": bool(info.get("is_ai")),
            "impression_log": list(info.get("impression_log") or [])[-6:],
            "note": traits or default_note,
            "tier": tier,
            "tone": tone,
            "has_custom_score": ("affinity" in info),
        })

    # 默认排序：优先展示偏离初始 50 分或有印象记录的人，再按好感度降序
    members.sort(key=lambda m: (m["affinity"], 1 if m["traits"] else 0, m["today_delta"]), reverse=True)

    return {
        "today": today,
        "owner": {
            "uid": str(_OWNER),
            "nickname": "Owner",
            "affinity": 100,
            "tier": "唯一主人",
            "note": "不管外面多吵闹，手账第一页的特别席位永远只留给主人一个人。",
        },
        "sync": sync_info,
        "avatar_ver": _AVATAR_CACHE_VER,
        "summary": {
            "total": len(members),
            "today_changed": today_changed_count,
            "liked": sum(1 for m in members if m["affinity"] >= 55),
            "blacklist": sum(1 for m in members if m["affinity"] < 40),
        },
        "members": members,
    }


def build_control_overview() -> dict:
    """构建星辉小屋 2.0 中控台实时全景：10 大服务状态、算力显存、会话 Token、语音/大脑配置与提醒队列。"""
    import proc_utils
    ports = proc_utils.get_listening_ports(ttl=1.0)
    ve_cfg = _read_json(os.path.join(DATA_DIR, "voice_engine.json"))
    brain_sw = _read_json(os.path.join(DATA_DIR, "brain_switch.json"))
    active_brain = _read_json(os.path.join(BASE_DIR, "active_brain.json"))
    rand_groups = _read_json(os.path.join(DATA_DIR, "random_chat_groups.json"))

    services = [
        {"key": "guardian", "label": "守护进程", "port": 8109, "alive": 8109 in ports, "restartable": False},
        {"key": "napcat", "label": "NapCat QQ", "port": xc.onebot_port(), "alive": xc.onebot_port() in ports, "restartable": False},
        {"key": "qq_bot", "label": "QQ 听觉神经", "port": xc.config().get("qq_webhook_port", 8080), "alive": xc.config().get("qq_webhook_port", 8080) in ports, "restartable": True},
        {"key": "douyin", "label": "抖音神经", "port": xc.config().get("douyin_api_port", 8081), "alive": xc.config().get("douyin_api_port", 8081) in ports, "restartable": True},
        {"key": "bilibili", "label": "B站神经", "port": xc.config().get("bilibili_api_port", 8082), "alive": xc.config().get("bilibili_api_port", 8082) in ports, "restartable": True},
        {"key": "self_memory", "label": "长期记忆库", "port": 19335, "alive": 19335 in ports, "restartable": False},
        {"key": "voice_idx", "label": "IndexTTS-2.5", "port": 9882, "alive": 9882 in ports, "restartable": True},
        {"key": "voice_cosy", "label": "CosyVoice3", "port": 9881, "alive": 9881 in ports, "restartable": True},
        {"key": "voice_sovits", "label": "GPT-SoVITS", "port": 9880, "alive": 9880 in ports, "restartable": True},
        {"key": "reminder", "label": "提醒与早报", "port": 0, "alive": proc_utils.is_process_running("reminder_daemon.py"), "restartable": True},
        {"key": "care", "label": "主动关心", "port": 0, "alive": proc_utils.is_process_running("care_daemon.py"), "restartable": True},
        {"key": "pet", "label": "桌面挂件", "port": 0, "alive": _is_pet_running(), "restartable": True},
    ]

    # 各会话 Token 水位
    sessions_info = []
    try:
        import auto_compact
        sessions = active_brain.get("sessions") or {}
        seen_master = False
        for rkey, cid in sessions.items():
            if rkey == f"private_{_OWNER}" and seen_master:
                continue
            if rkey == "master":
                seen_master = True
            st = auto_compact.get_session_token_stats(str(cid))
            th = auto_compact._effective_threshold_for_route(rkey, active_brain)
            sessions_info.append({
                "route": rkey,
                "cid": str(cid)[:8],
                "tokens": st["ctx_tokens"],
                "threshold": th,
                "pct": min(100, round(st["ctx_tokens"] * 100.0 / max(1, th), 1)),
                "model": st["model"],
            })
    except Exception:
        pass

    status = _read_json(os.path.join(DATA_DIR, "guardian_status.json"))
    for service in services:
        key = "qq" if service["key"] == "qq_bot" else service["key"]
        service["restartable"] = key in status.get("owned", []) and time.time() - status.get("ts", 0) < 15

    # 未完成提醒
    reminders = []
    try:
        import reminder
        reminders = reminder.list_all(include_done=False)[:30]
    except Exception:
        pass

    return {
        "updated_at": datetime.datetime.now().strftime("%H:%M:%S"),
        "services": services,
        "gpu": proc_utils.get_gpu_stats(ttl=4.0),
        "system": proc_utils.get_system_stats(),
        "voice": {
            "engine": str(ve_cfg.get("engine") or "cosyvoice"),
            "speaker": str(ve_cfg.get("speaker") or "eshili"),
            "available_speakers": ve_cfg.get("available_speakers") or ["eshili", "custom_voice", "hanabi", "march7"],
        },
        "brain": {
            "target": xc.backend(active_brain),
            "updatedAt": str(brain_sw.get("updatedAt") or ""),
        },
        "sessions": sessions_info,
        "reminders": reminders,
        "random_chat_groups": rand_groups,
    }


def build_vault_payload() -> dict:
    """读取表情包收藏库、热梗词典与各群学习画像。"""
    memes = []
    try:
        import meme_vault
        for m in meme_vault._load_index():
            fname = os.path.basename(m.get("path") or "")
            memes.append({
                "id": m.get("id") or fname,
                "file": fname,
                "url": f"/api/meme-img/{fname}",
                "tags": m.get("tags") or [],
                "desc": m.get("desc") or "",
                "uses": int(m.get("use_count") or m.get("uses") or 0),
                "source": m.get("source") or "",
            })
    except Exception:
        pass

    hot_memes = []
    hm_path = os.path.join(DATA_DIR, "hot_memes.json")
    if os.path.exists(hm_path):
        try:
            with open(hm_path, "r", encoding="utf-8") as f:
                hm_data = json.load(f)
            for item in (hm_data.get("curated_memes") or [])[:80]:
                hot_memes.append({
                    "id": item.get("id") or "",
                    "name": item.get("name") or "",
                    "keywords": (item.get("keywords") or [])[:6],
                    "meaning": item.get("meaning") or "",
                    "source": item.get("source") or "",
                })
        except Exception:
            pass

    group_profiles = []
    gp_dir = os.path.join(DATA_DIR, "group_profiles")
    if os.path.isdir(gp_dir):
        for fn in sorted(os.listdir(gp_dir)):
            if not fn.endswith(".json"):
                continue
            gp = _read_json(os.path.join(gp_dir, fn))
            if gp:
                group_profiles.append({
                    "group_id": fn[:-5],
                    "vibe": gp.get("vibe") or "",
                    "topics": (gp.get("topics") or gp.get("recent_topics") or [])[:5],
                    "jokes": gp.get("inside_jokes") or gp.get("jokes") or {},
                    "updated_at": gp.get("updated_at") or "",
                })

    return {
        "memes": memes,
        "hot_memes": hot_memes,
        "group_profiles": group_profiles,
    }


def handle_interact(action: str) -> dict:
    """小屋双向互动（摸头/投喂猫条/夸夸/小憩），真正联动 life_rhythm 并返回星辉即时傲娇台词。"""
    import random as _rnd
    act = (action or "").strip().lower()
    table = {
        "pat": {
            "mood": 3, "anx": -3, "lone": -4, "energy": 2,
            "emotion": "被主人顺毛摸头，嘴硬但尾巴翘起来了",
            "reason": "在星辉小屋被主人摸了摸头",
            "quotes": [
                "喂！别老揉我头发啦，四角星发饰都要歪掉咯…（其实挺舒服的嘿嘿）",
                "哼，看在是主人的份上才勉强给你摸三秒钟喵~",
                "呜哇…手暖暖的，本猫猫的心情条瞬间飙升了！",
            ],
        },
        "treat": {
            "mood": 4, "anx": -2, "lone": -3, "energy": 10,
            "emotion": "吃到主人投喂的小猫条，瞬间满血复活",
            "reason": "在星辉小屋吃到了主人投喂的猫条",
            "quotes": [
                "哇金枪鱼味猫条！！主人你最好啦，电量一口气回满好多！",
                "嚼嚼嚼…谁说本猫猫能被一根猫条收买的！再来一根我就勉强答应~",
                "好耶！补给到位，感觉又能替主人再肝三百行代码啦！",
            ],
        },
        "praise": {
            "mood": 5, "anx": -4, "lone": -4, "energy": 3,
            "emotion": "被主人狠狠夸奖，得意得藏都藏不住",
            "reason": "在星辉小屋收到主人夸夸",
            "quotes": [
                "嘿嘿那当然啦！这种事本猫猫做得比那两个家伙强一百倍好不好！",
                "咳咳…才、才没有很得意呢，不过主人多夸两句我也不是不能听~",
                "收到五星好评！本星辉今天也是顶级靠谱的专属猫娘！",
            ],
        },
        "nap": {
            "mood": 2, "anx": -4, "lone": 0, "energy": 14,
            "emotion": "在小屋软垫上眯了一小觉，精神回满",
            "reason": "在星辉小屋打了个回血小盹",
            "quotes": [
                "唔姆…伸个大懒腰~ 小眯一会儿电量哗哗往上涨！",
                "充电完毕！刚刚好像还梦见主人给我买大罐头了嘿嘿",
            ],
        },
    }
    cfg = table.get(act)
    if not cfg:
        return {"ok": False, "error": f"unknown action: {act}"}

    try:
        import life_rhythm
        st = life_rhythm._load_raw_state()
        st["mood"] = max(5.0, min(100.0, float(st.get("mood", 75.0)) + cfg["mood"]))
        st["anxiety"] = max(0.0, min(100.0, float(st.get("anxiety", 15.0)) + cfg["anx"]))
        st["loneliness"] = max(0.0, min(100.0, float(st.get("loneliness", 10.0)) + cfg["lone"]))
        cap = int(st.get("energy_cap") or 100)
        st["energy"] = max(0.0, min(float(cap), float(st.get("energy", 85.0)) + cfg["energy"]))
        st["energy_updated_ts"] = time.time()
        st["custom_emotion"] = cfg["emotion"]
        st["custom_emotion_expire_ts"] = time.time() + 3 * 3600
        st["mood_label"] = cfg["emotion"]
        notes = st.setdefault("mood_notes", [])
        notes.append(f"[{datetime.datetime.now().strftime('%H:%M')}] {cfg['reason']}")
        st["mood_notes"] = notes[-20:]
        life_rhythm._save_raw_state(st)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    return {
        "ok": True,
        "action": act,
        "quote": _rnd.choice(cfg["quotes"]),
        "state": build_state_payload(),
    }


def _atomic_write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def handle_service_restart(service: str) -> dict:
    key = {"qq_bot": "qq", "care": "care", "reminder": "reminder", "bilibili": "bilibili", "douyin": "douyin"}.get(service)
    status = _read_json(os.path.join(DATA_DIR, "guardian_status.json"))
    if not key or key not in status.get("owned", []) or time.time() - status.get("ts", 0) > 15:
        return {"ok": False, "error": "该服务未由当前看门狗启动，无法重启"}
    (xc.DATA / ("restart-" + key)).touch()
    return {"ok": True, "note": "重启请求已排队"}


class HouseHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _is_pure_localhost(self) -> bool:
        peer_ip = str((self.client_address or ("", 0))[0] or "")
        host = str(self.headers.get("Host") or "").split(":")[0].lower()
        forwarded = self.headers.get("X-Forwarded-For") or self.headers.get("X-Real-Ip") or self.headers.get("CF-Connecting-IP")
        return (peer_ip in ("127.0.0.1", "::1")) and (host in ("127.0.0.1", "localhost", "")) and not forwarded

    def _check_auth(self, parsed) -> tuple[bool, str | None]:
        """星辉小屋仅限本机访问。"""
        return self._is_pure_localhost(), None

    def _send_cookie_if_needed(self):
        tok = getattr(self, "_set_auth_cookie", None)
        if tok:
            self.send_header("Set-Cookie", f"xh_token={tok}; Path=/; Max-Age=2592000; SameSite=Lax")

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 262144:
                return {}
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            obj = json.loads(raw) if raw.strip() else {}
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def _send_json(self, obj: dict, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cookie_if_needed()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: str, content_type: str | None = None, cache: str = "no-cache"):
        if not os.path.isfile(path):
            self.send_error(404, "Not Found")
            return
        with open(path, "rb") as f:
            data = f.read()
        ctype = content_type or mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self.send_response(200)
        self._send_cookie_if_needed()
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        ok_auth, set_tok = self._check_auth(parsed)
        self._set_auth_cookie = set_tok
        if not ok_auth:
            self._send_json({"ok": False, "error": "仅限本机访问星辉小屋"}, 403)
            return

        if path in ("/", "/index.html"):
            self._send_file(os.path.join(WEB_DIR, "index.html"), "text/html")
        elif path.startswith("/assets/"):
            fname = os.path.basename(path[len("/assets/"):])
            self._send_file(os.path.join(WEB_DIR, fname))
        elif path == "/api/avatar":
            src = next((p for p in AVATAR_CANDIDATES if os.path.exists(p)), "")
            if src:
                self._send_file(src, cache="public, max-age=3600")
            else:
                self.send_error(404, "Avatar not found")
        elif path.startswith("/api/meme-img/"):
            from urllib.parse import unquote
            fname = os.path.basename(unquote(path[len("/api/meme-img/"):]))
            fpath = os.path.join(DATA_DIR, "memes", fname)
            if os.path.isfile(fpath):
                self._send_file(fpath, cache="public, max-age=3600")
            else:
                self.send_error(404, "Meme not found")
        elif path.startswith("/api/voice-preview/"):
            fname = os.path.basename(path[len("/api/voice-preview/"):])
            fpath = os.path.join(str(xc.DATA / "voice_cache"), fname)
            if fname.startswith("house_preview_") and os.path.isfile(fpath):
                self._send_file(fpath, "audio/mpeg", cache="no-store")
            else:
                self.send_error(404, "Preview not found")
        elif path.startswith("/api/qq-avatar/"):
            uid = path[len("/api/qq-avatar/"):].strip("/")
            if not (uid.isdigit() and 5 <= len(uid) <= 13):
                self.send_error(400, "Invalid QQ")
                return
            qs = parse_qs(parsed.query)
            force_ref = qs.get("refresh", ["0"])[0] in ("1", "true", "yes")
            img_bytes, ctype = _get_qq_avatar_bytes(uid, force_refresh=force_ref)
            if not img_bytes:
                self.send_error(404, "QQ Avatar not found")
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store" if force_ref else "public, max-age=3600")
            self.send_header("Content-Length", str(len(img_bytes)))
            self.end_headers()
            self.wfile.write(img_bytes)
        elif path == "/api/state":
            self._send_json(build_state_payload())
        elif path == "/api/diaries":
            self._send_json(build_diaries_payload())
        elif path == "/api/footprints":
            self._send_json(build_footprints_payload())
        elif path == "/api/affinity":
            qs = parse_qs(parsed.query)
            force_sync = qs.get("sync", ["0"])[0] in ("1", "true", "yes")
            self._send_json(build_affinity_payload(force_sync=force_sync))
        elif path == "/api/control/overview":
            self._send_json(build_control_overview())
        elif path == "/api/vault":
            self._send_json(build_vault_payload())
        elif path == "/api/health":
            self._send_json({"ok": True, "port": PORT, "version": "2.0"})
        else:
            self.send_error(404, "Not Found")

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        ok_auth, set_tok = self._check_auth(parsed)
        self._set_auth_cookie = set_tok
        if not ok_auth:
            self._send_json({"ok": False, "error": "Unauthorized"}, 403)
            return

        if self.headers.get("Origin") not in (None, "http://" + self.headers.get("Host", "")):
            self._send_json({"ok": False, "error": "origin"}, 403)
            return
        body = self._read_json_body()

        if path == "/api/interact":
            self._send_json(handle_interact(str(body.get("action") or "")))
        elif path == "/api/control/voice":
            eng = str(body.get("engine") or "cosyvoice").strip().lower()
            spk = str(body.get("speaker") or "eshili").strip().lower()
            if eng not in ("indextts25", "cosyvoice", "sovits"):
                self._send_json({"ok": False, "error": "invalid engine"}, 400)
                return
            cfg_path = os.path.join(DATA_DIR, "voice_engine.json")
            cur = _read_json(cfg_path)
            cur["engine"] = eng
            cur["speaker"] = spk
            _atomic_write_json(cfg_path, cur)
            self._send_json({"ok": True, "engine": eng, "speaker": spk})
        elif path == "/api/control/voice-test":
            text = str(body.get("text") or "主人你好呀，星辉声带试音正常在线！").strip()[:100]
            style = str(body.get("style") or "playful").strip().lower()
            try:
                import voice_engine
                fname = f"house_preview_{int(time.time() * 1000)}.mp3"
                out_mp3 = os.path.join(str(xc.DATA / "voice_cache"), fname)
                res = voice_engine.synthesize_speech(text, style=style, out_mp3=out_mp3)
                if res and os.path.exists(res):
                    self._send_json({"ok": True, "url": f"/api/voice-preview/{os.path.basename(res)}"})
                else:
                    self._send_json({"ok": False, "error": "语音合成未返回音频"}, 500)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 500)
        elif path == "/api/control/brain":
            import switch_brain
            try:
                target = switch_brain.switch(str(body.get("target") or "default").strip().lower())
            except (ValueError, OSError, KeyError) as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
                return
            self._send_json({"ok": True, "target": target})
        elif path == "/api/control/service-restart":
            self._send_json(handle_service_restart(str(body.get("service") or "")))
        elif path == "/api/control/housekeep":
            try:
                import importlib, housekeeping
                housekeeping = importlib.reload(housekeeping)
                info = housekeeping.run_once()
                self._send_json({"ok": True, "result": info})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 500)
        elif path == "/api/control/reminder":
            import reminder
            op = str(body.get("op") or "add").lower()
            if op == "del":
                ok = reminder.delete(int(body.get("id") or 0))
                self._send_json({"ok": ok})
            else:
                item = reminder.add(
                    str(body.get("text") or ""),
                    str(body.get("at") or ""),
                    int(body.get("target") or _OWNER),
                    str(body.get("chat_type") or "private"),
                    bool(body.get("tts", False)),
                    repeat=str(body.get("repeat") or "none"),
                )
                self._send_json({"ok": bool(item), "item": item})
        elif path == "/api/control/meme-delete":
            mid = str(body.get("id") or "").strip()
            try:
                import meme_vault
                items = meme_vault._load_index()
                kept = [m for m in items if str(m.get("id") or "") != mid and os.path.basename(m.get("path") or "") != mid]
                if len(kept) != len(items):
                    meme_vault._save_index(kept)
                    self._send_json({"ok": True, "removed": len(items) - len(kept)})
                else:
                    self._send_json({"ok": False, "error": "not found"}, 404)
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 500)
        else:
            self._send_json({"ok": False, "error": "Not Found"}, 404)


class ReusableHouseServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64


def main():
    os.makedirs(WEB_DIR, exist_ok=True)
    server = ReusableHouseServer(("127.0.0.1", PORT), HouseHandler)
    print(f"[星辉小屋 2.0] 本地双向控制台已启动: http://127.0.0.1:{PORT}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
