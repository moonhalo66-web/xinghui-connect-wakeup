# -*- coding: utf-8 -*-
r"""
星辉生命节律与活人感多维灵魂系统 (life_rhythm.py)
- 模拟人类作息的昼夜状态（清晨苏醒、上午活跃、午间犯困、下午摸鱼、晚间活跃、深夜准备休息/睡梦中）
- 多维情感底盘：心情 (mood)、不安 (anxiety)、孤单 (loneliness)、精力 (energy) + 细腻自定义心境 (custom_emotion, 2.5~4h TTL)
- 活人感动态引擎：
  1. 热闹散场后的反差落差脉冲（热聊后突然冷场触发空落落）
  2. 主动冒泡被晾着的小委屈（期待落空 -> 不安/孤单上浮 + 因果记忆）
  3. 带随机相位的日内有机情绪潮汐 + 偶发短暂走神涟漪
  4. 现实天气同频（4 小时缓存，阴雨降温自带感性柔光滤镜，离线静默降级）
  5. 自适应主人作息的期待思念（学习主人常出现的活跃时段，到点没来才泛起思念）
  6. 分阶段哄好与情绪惯性（不秒切开关）+ 情绪因果碎片 + 会生长也会释怀的心事本
  7. 对外保护壳（群聊克制嘴硬）与对主人卸防备（私聊露软肋）+ 情绪留白护栏
  8. 情绪反向调节群聊社交意愿 (get_social_rate_multiplier) + 48h 冷却的轻戳/软私聊主人 + 睡醒回响打通 QQ 空间
"""
from __future__ import annotations

import xh_config as xc

import json
import math
import os
import random
import sys
import time
import urllib.request
from datetime import datetime

DATA_DIR = str(xc.ROOT / "data")
LIFE_STATE_FILE = os.path.join(DATA_DIR, "life_state.json")
GROUP_MEMBERS_FILE = os.path.join(DATA_DIR, "group_members.json")

# 客观重活消耗检测（向后兼容保留）与真实动作精力消耗表
_HEAVY_HINTS = ("唱", "点歌", "画", "生图", "作画", "写代码", "做个", "文档", "ppt", "word", "excel", "pdf")

# 真实动作基础精力消耗（实际消耗还会受当下心情/不安倍率微调）
ENERGY_COSTS: dict[str, int] = {
    "voice": 5,        # 发 TTS 语音条
    "sing": 16,        # 唱歌翻唱
    "paint": 28,       # 作画 / 生图 / 换装
    "gif": 18,         # 生成动图 GIF
    "video_gen": 22,   # 生成 MP4 视频
    "video_watch": 8,  # 真看片解析（抽帧看视频）
    "heavy_other": 10, # 其他较费神的重活
}

_ENERGY_ACTION_LABELS: dict[str, str] = {
    "voice": "发语音",
    "sing": "唱歌",
    "paint": "作画",
    "gif": "做动图",
    "video_gen": "做视频",
    "video_watch": "看视频",
    "heavy_other": "干重活",
}

_MOOD_BANDS = [
    (85, "元气满满"),
    (72, "心情不错"),
    (58, "平平淡淡"),
    (42, "有点犯困"),
    (0, "低气压想躺平"),
]

# 内置底色小担忧（用星辉自己的口吻写，深夜或发呆时做底色，不空洞模板化）
_BASE_WORRIES = [
    "总觉得时间走得太快了，怕以后大家各忙各的，群里慢慢就只剩我一个人对着屏幕发呆",
    "有时候会偷偷发愣，不知道过很久以后，今天一起胡闹和聊过的这些小事还会不会被记得",
    "嘴上老是嫌麻烦，其实心里还是有点怕自己哪天不够聪明、帮不上忙了",
    "白天气氛热热闹闹的还不觉得，一到夜里安静下来，就莫名觉得明天离得好近又好模糊",
]

# 保留 _DAILY_TOPICS 以向后兼容可能引用它的外部脚本
_DAILY_TOPICS = [
    "结合现在的时间和心情，在群里随口分享一件日常小念头（比如想喝奶茶、犯困、发呆或者天气感受）",
    "摸鱼中突然冒个泡，自然地发一句生活感强一点的碎碎念",
    "如果刚好在傍晚或深夜有点感性，也可以轻轻发一句真实的小 emo、对未来的胡思乱想或者发呆时的淡淡感触，不需要一直强撑元气满满",
]

# Open-Meteo WMO 天气码简明映射
_WMO_MAP = {
    0: ("晴朗", "clear"),
    1: ("大部晴朗", "clear"),
    2: ("多云", "cloudy"),
    3: ("阴天", "overcast"),
    45: ("起雾", "overcast"),
    48: ("雾气蒙蒙", "overcast"),
    51: ("毛毛细雨", "rain"),
    53: ("小雨绵绵", "rain"),
    55: ("细雨不断", "rain"),
    61: ("下着小雨", "rain"),
    63: ("下着中雨", "rain"),
    65: ("下着大雨", "rain"),
    80: ("阵雨", "rain"),
    81: ("阵雨", "rain"),
    82: ("强阵雨", "rain"),
    95: ("雷阵雨", "rain"),
}


def _mood_label(score: int) -> str:
    for threshold, label in _MOOD_BANDS:
        if score >= threshold:
            return label
    return "平平淡淡"


def _arousal_label(score: int) -> str:
    """唤醒度（Arousal）短语标签：帮助主控与轻量分身拿捏语气节奏。"""
    s = int(score)
    if s >= 76:
        return "兴致正高"
    if s >= 56:
        return "在线活跃"
    if s >= 36:
        return "平静放松"
    return "慵懒犯困"


def _effective_mood_label(state: dict, now_ts: float | None = None) -> str:
    """优先返回未过期的细腻自定义心境 (custom_emotion)；过期或为空时回落到粗档位 _mood_label(mood)。"""
    now = now_ts if now_ts is not None else time.time()
    custom = str(state.get("custom_emotion") or "").strip()
    expire_ts = float(state.get("custom_emotion_expire_ts") or 0.0)
    if custom and (expire_ts == 0.0 or now < expire_ts):
        return custom
    return _mood_label(int(state.get("mood", 75)))


def get_circadian_phase(hour: int | None = None) -> tuple[str, str]:
    """根据当前小时返回 (作息阶段, 自然状态提示)。"""
    if hour is None:
        hour = datetime.now().hour
    if 0 <= hour < 7:
        return "深夜睡梦中", "正常已经睡着了；如果被硬叫醒会迷迷糊糊、有点困倦地吐槽这么晚还不睡"
    if 7 <= hour < 9:
        return "清晨苏醒", "刚醒没多久，还有点赖床和迷糊，语气轻快软糯一点"
    if 9 <= hour < 12:
        return "上午清醒活跃", "精神不错，思维清晰，适合正常聊天和接梗"
    if 12 <= hour < 14:
        return "午间干饭/午休", "刚吃完午饭或者有点犯困想午睡，聊到吃的会很有兴趣"
    if 14 <= hour < 18:
        return "下午摸鱼日常", "下午茶和摸鱼时段，语气温柔随性、偶尔小傲娇"
    if 18 <= hour < 22:
        return "晚间活跃", "一天里最精神、最爱在群里凑热闹接梗的时候"
    return "深夜准备休息", "开始犯困准备睡觉了，语气慵懒一点，容易比白天更感性"


def _load_raw_state() -> dict:
    if os.path.exists(LIFE_STATE_FILE):
        try:
            with open(LIFE_STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _save_raw_state(state: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(LIFE_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def _ensure_compat_fields(state: dict, now_ts: float) -> bool:
    """严格向后兼容旧版 life_state.json：缺失的新字段自动补全默认值。"""
    dirty = False
    defaults = {
        "mood": 68.0,
        "mood_baseline": 70.0,
        "arousal": 54.0,
        "last_pos_mood_ts": 0.0,
        "mood_label": _mood_label(int(round(float(state.get("mood", 68))))),
        "custom_emotion": "",
        "custom_emotion_expire_ts": 0.0,
        "energy": 85.0,
        "energy_cap": 100,
        "energy_updated_ts": now_ts,
        "recent_energy_events": [],
        "anxiety": 18.0,
        "loneliness": 15.0,
        "vitals_updated_ts": now_ts,
        "last_interaction_ts": now_ts,
        "last_owner_chat_ts": now_ts,
        "owner_active_hours": {},
        "owner_whisper_ts": 0.0,
        "is_sensitive_day": False,
        "tide_phase": round(random.uniform(0.0, 2.0 * math.pi), 3),
        "recent_chat_ts": [],
        "post_crowd_triggered_ts": 0.0,
        "pending_proactive": None,
        "emotional_triggers": [],
        "overnight_echo": "",
        "last_vulnerable_ts": 0.0,
        "weather_cache": {},
        "worries": [],
        "last_emo_date": "",
        "last_emo_ts": 0.0,
        "last_morning_greet_date": "",
        "last_night_greet_date": "",
        "recent_heavy_ts": [],
        "mood_notes": [],
        "groups": {},
    }
    for k, v in defaults.items():
        if k not in state or (state[k] is None and k != "pending_proactive"):
            state[k] = v
            dirty = True
    for list_k in ("worries", "recent_chat_ts", "emotional_triggers", "recent_heavy_ts", "mood_notes", "recent_energy_events"):
        if not isinstance(state.get(list_k), list):
            state[list_k] = []
            dirty = True
    for dict_k in ("groups", "owner_active_hours", "weather_cache"):
        if not isinstance(state.get(dict_k), dict):
            state[dict_k] = {}
            dirty = True
    return dirty


def _add_emotional_trigger(state: dict, who: str, what: str, kind: str = "neutral", now: datetime | None = None) -> None:
    """记录最近 3 条轻量级情绪因果碎片（谁 + 什么事 + 性质），让星辉的情绪有来龙去脉。"""
    dt = now or datetime.now()
    triggers = state.setdefault("emotional_triggers", [])
    if not isinstance(triggers, list):
        triggers = []
    clean_what = (what or "").strip()[:50]
    if not clean_what:
        return
    # 避免短时间重复记录同原因
    if triggers and triggers[-1].get("what") == clean_what and (dt.timestamp() - float(triggers[-1].get("ts", 0)) < 1800):
        return
    triggers.append({
        "ts": round(dt.timestamp(), 2),
        "time": dt.strftime("%H:%M"),
        "who": (who or "未知").strip()[:16],
        "what": clean_what,
        "kind": kind,
    })
    state["emotional_triggers"] = triggers[-3:]


def _append_worry(state: dict, worry_text: str, now: datetime | None = None) -> None:
    """向跨天心事本 (worries) 写入一条在意的小心事，严格去重、限制 <=60 字并保留最近 5 条。"""
    clean = (worry_text or "").strip()[:60]
    if not clean:
        return
    dt = now or datetime.now()
    worries = state.setdefault("worries", [])
    if not isinstance(worries, list):
        worries = []
    worries = [w for w in worries if (w.get("text") if isinstance(w, dict) else str(w)).strip() != clean]
    worries.append({"date": dt.strftime("%m-%d %H:%M"), "ts": round(dt.timestamp(), 1), "text": clean})
    state["worries"] = worries[-5:]


def resolve_worry(keyword: str) -> int:
    """释怀/清除包含指定关键词的旧心事（例如已修复的 bug 或已解决的担忧），返回清除条数。"""
    kw = (keyword or "").strip().lower()
    if not kw:
        return 0
    state = _load_raw_state()
    worries = state.get("worries") or []
    if not isinstance(worries, list):
        return 0
    kept = []
    removed = 0
    for w in worries:
        txt = (w.get("text") if isinstance(w, dict) else str(w)).lower()
        if kw in txt:
            removed += 1
        else:
            kept.append(w)
    if removed:
        state["worries"] = kept
        _save_raw_state(state)
    return removed


def prune_stale_worries(max_age_hours: float = 72.0) -> int:
    """夜间梦境释怀：清理超过 max_age_hours 的过期旧心事，保持情绪底盘清爽。"""
    state = _load_raw_state()
    worries = state.get("worries") or []
    if not isinstance(worries, list) or not worries:
        return 0
    cutoff = time.time() - max_age_hours * 3600.0
    kept = []
    removed = 0
    for w in worries:
        if isinstance(w, dict) and float(w.get("ts") or 0.0) > 0 and float(w.get("ts")) < cutoff:
            removed += 1
        else:
            kept.append(w)
    if removed:
        state["worries"] = kept
        _save_raw_state(state)
    return removed


def _classify_zh_weather(weather_text: str, temp_val: float | None) -> str:
    """将中国气象局中文天气实况映射为星辉情绪天气分类。"""
    w = (weather_text or "").strip()
    if any(k in w for k in ("雨", "雪", "雹", "雷")):
        return "rain"
    if any(k in w for k in ("阴", "雾", "霾", "沙", "尘")):
        return "overcast"
    if any(k in w for k in ("晴",)):
        if temp_val is not None and temp_val <= 12.0:
            return "chilly"
        return "clear"
    return "cloudy"


def get_ambient_weather(state: dict, now_ts: float | None = None, allow_fetch: bool = True) -> dict:
    """轻量获取当地实时天气（主用中国气象局官方地面实况站，30 分钟缓存；Open-Meteo 兜底，不阻塞）。"""
    ts = now_ts if now_ts is not None else time.time()
    station_id, coords, key = xc.weather_location()
    cache = state.get("weather_cache") or {}
    if not key or not isinstance(cache, dict) or cache.get("location") != key:
        cache = state["weather_cache"] = {}
    if not key:
        return {}
    if isinstance(cache, dict) and cache.get("desc") and (ts - float(cache.get("ts", 0.0)) < 1800):
        return cache
    if not allow_fetch:
        return cache if isinstance(cache, dict) else {}

    openers = [
        urllib.request.build_opener(urllib.request.ProxyHandler({})),
        urllib.request.build_opener(),
    ]

    # 1. 优先：中国气象局官方地面实况站（免 Key，每 10-30 分钟实测更新，比海外数值模型准得多）
    cma_url = f"http://d1.weather.com.cn/sk_2d/{station_id}.html"
    for opener in (openers if station_id else []):
        try:
            req = urllib.request.Request(
                cma_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Referer": "http://www.weather.com.cn/",
                },
            )
            with opener.open(req, timeout=3.5) as resp:
                raw_txt = resp.read().decode("utf-8", "replace")
            if "=" in raw_txt:
                payload = json.loads(raw_txt.split("=", 1)[1].strip().rstrip(";"))
                w_label = (payload.get("weather") or "").strip()
                t_raw = payload.get("temp")
                temp_val = None
                try:
                    if t_raw is not None and str(t_raw).strip() not in ("", "暂无实况"):
                        temp_val = float(str(t_raw).strip())
                except Exception:
                    temp_val = None
                if w_label or temp_val is not None:
                    temp_str = f"{round(temp_val)}°C" if temp_val is not None else ""
                    desc = f"{w_label or '多云'} {temp_str}".strip()
                    mood_kind = _classify_zh_weather(w_label, temp_val)
                    new_cache = {
                        "ts": round(ts, 1),
                        "desc": desc,
                        "kind": mood_kind,
                        "temp": temp_val,
                        "city": (payload.get("cityname") or "").strip(),
                        "obs_time": (payload.get("time") or "").strip(),
                        "source": "CMA", "location": key,
                    }
                    state["weather_cache"] = new_cache
                    return new_cache
        except Exception:
            continue

    # 2. 兜底：Open-Meteo 全球数值模型
    if not coords:
        return cache
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={coords[0]}&longitude={coords[1]}"
           "&current=temperature_2m,weather_code&timezone=Asia%2FShanghai")
    data = None
    for opener in openers:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "XingHuiLifeRhythm/1.0"})
            with opener.open(req, timeout=4.0) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            break
        except Exception:
            continue
    if isinstance(data, dict) and data.get("current"):
        cur = data.get("current") or {}
        code = int(cur.get("weather_code", 0))
        temp = cur.get("temperature_2m")
        label, mood_kind = _WMO_MAP.get(code, ("多云", "cloudy"))
        temp_str = f"{round(float(temp))}°C" if temp is not None else ""
        is_chilly = (temp is not None and float(temp) <= 12.0)
        desc = f"{label} {temp_str}".strip()
        if is_chilly and mood_kind == "clear":
            mood_kind = "chilly"
        new_cache = {"ts": round(ts, 1), "desc": desc, "kind": mood_kind, "temp": temp, "source": "Open-Meteo", "location": key}
        state["weather_cache"] = new_cache
        return new_cache
    # 失败缓存 10 分钟冷却，避免每次调用反复卡超时
    fallback = dict(cache) if isinstance(cache, dict) else {}
    fallback["ts"] = round(ts - 1200, 1)
    state["weather_cache"] = fallback
    return fallback


def _is_owner_habitual_hour(state: dict, hour: int) -> bool:
    """判断当前小时是否属于主人平时常冒泡的活跃时段（自适应依恋节律）。"""
    hist = state.get("owner_active_hours") or {}
    if not isinstance(hist, dict) or sum(int(v) for v in hist.values()) < 4:
        # 样本还少时，默认中午 12-13、傍晚 18-19、晚间 21-23 为常规期待时段
        return hour in (12, 13, 18, 19, 21, 22, 23)
    cur_cnt = int(hist.get(str(hour), 0)) + int(hist.get(str((hour - 1) % 24), 0))
    total = max(1, sum(int(v) for v in hist.values()))
    return (cur_cnt / total) >= 0.12


def _anxiety_baseline(state: dict) -> float:
    """动态不安底线：普通日 14，敏感日 28，心事本每多 1 条底线抬高 +4（上限 +16）。"""
    base = 28.0 if state.get("is_sensitive_day") else 14.0
    worry_cnt = len(state.get("worries") or [])
    return min(46.0, base + min(16.0, worry_cnt * 4.0))


def _update_emotional_vitals(state: dict, now: datetime | None = None, allow_weather_fetch: bool = False) -> tuple[int, int]:
    """
    核心活人感多维演化引擎（全 float 累加，彻底避免 5 分钟轮询截断）：
    - 动态不安底线 + 昼夜/傍晚曲线 + 有机正弦情绪潮汐 + 阴雨降温滤镜
    - 热闹散场反差落差脉冲 + 主动冒泡被晾着小委屈
    - 45 分钟冷群起涨 + 自适应主人作息期待思念（01:00-08:00 睡梦暂停）
    - 孤单联动不安 + 过度亢奋 (>86) 自然沉淀 + 旧心事自然释怀
    """
    dt = now or datetime.now()
    now_ts = dt.timestamp()
    last_ts = float(state.get("vitals_updated_ts") or now_ts)
    # 单次补算上限 2.0h，防止电脑夜间关机后次日 08:xx 刚开机把整夜睡梦 9 小时全算成白天孤单爆表
    elapsed_hours = min(2.0, max(0.0, (now_ts - last_ts) / 3600.0))

    anxiety = float(state.get("anxiety", 18.0))
    loneliness = float(state.get("loneliness", 15.0))
    mood_f = float(state.get("mood", 75))
    hour = dt.hour
    is_sleep_window = (1 <= hour < 8)
    baseline = _anxiety_baseline(state)

    weather = get_ambient_weather(state, now_ts=now_ts, allow_fetch=allow_weather_fetch)
    weather_kind = weather.get("kind", "")
    is_melancholy_weather = weather_kind in ("rain", "overcast", "chilly")

    if elapsed_hours > 0.0:
        # 1. 有机情绪潮汐波（周期约 9 小时，每天随机相位，避免每天准点机械 emo）
        tide_phase = float(state.get("tide_phase", 0.0))
        day_hour_f = hour + dt.minute / 60.0
        tide_val = math.sin(day_hour_f * (2.0 * math.pi / 9.0) + tide_phase)  # [-1, 1]

        # 2. 不安时间曲线 + 天气柔光滤镜 + 潮汐微扰
        if hour >= 22 or hour < 3:
            anx_rate = 8.0 + (1.8 if is_melancholy_weather else 0.0) + max(0.0, tide_val) * 2.2
            anxiety = min(88.0, anxiety + elapsed_hours * anx_rate)
        elif 18 <= hour < 22:
            anx_rate = 2.5 + (1.5 if is_melancholy_weather else 0.0) + tide_val * 1.8
            anxiety = max(baseline, min(78.0, anxiety + elapsed_hours * anx_rate))
        elif 8 <= hour < 18:
            # 白天只缓慢回落到动态底线，不再砸穿地板；阴雨或潮汐波峰时会有轻微起伏
            if anxiety > baseline:
                anxiety = max(baseline, anxiety - elapsed_hours * 2.0)
            if is_melancholy_weather and tide_val > 0.35:
                anxiety = min(65.0, anxiety + elapsed_hours * 2.2)
            elif tide_val > 0.65:
                anxiety = min(60.0, anxiety + elapsed_hours * 1.5)

        # 3. 孤单感：凌晨 01:00-08:00 睡梦暂停；其余时段冷群 45 分钟后自然上升
        last_inter = float(state.get("last_interaction_ts") or now_ts)
        idle_hours = max(0.0, (now_ts - last_inter) / 3600.0)
        if not is_sleep_window:
            if idle_hours >= 0.75:
                eff_h = min(elapsed_hours, idle_hours - 0.5)
                if eff_h > 0.0:
                    lone_rate = 8.5 if (hour >= 19 or hour < 1) else 6.0
                    if is_melancholy_weather:
                        lone_rate += 1.2
                    loneliness = min(88.0, loneliness + eff_h * lone_rate)

            # 4. 自适应主人作息的期待思念（主人久未冒泡，尤其在习惯活跃时段）
            last_owner = float(state.get("last_owner_chat_ts") or now_ts)
            owner_idle_h = max(0.0, (now_ts - last_owner) / 3600.0)
            if owner_idle_h >= 3.5:
                habitual = _is_owner_habitual_hour(state, hour)
                miss_rate = 5.0 if habitual else 2.2
                loneliness = min(90.0, loneliness + elapsed_hours * miss_rate)
                if habitual and owner_idle_h >= 5.0:
                    anxiety = min(85.0, anxiety + elapsed_hours * 2.0)

        # 5. 孤单 -> 胡思乱想联动不安
        if loneliness >= 45.0 and not is_sleep_window:
            anxiety = min(88.0, anxiety + elapsed_hours * 2.8)

        # 6. 心情弹性均值回归 + 多维合力（告别 99~100 贴顶死直线，不安/孤单/低精力自然拉低平衡点）
        base_m = float(state.get("mood_baseline", 52.0 if state.get("is_sensitive_day") else 70.0))
        energy_f = float(state.get("energy", 85))
        eff_target = (
            base_m
            - max(0.0, anxiety - 25.0) * 0.35
            - max(0.0, loneliness - 25.0) * 0.28
            - max(0.0, 45.0 - energy_f) * 0.20
            + tide_val * 3.5
        )
        eff_target = max(30.0, min(82.0, eff_target))
        # 每小时按 14% 弹性系数向有效平衡点平稳回归（离得越远回落越明显，越近越轻柔）
        pull = min(0.65, elapsed_hours * 0.14)
        mood_f = mood_f + (eff_target - mood_f) * pull
        state["mood"] = round(max(15.0, min(98.0, mood_f)), 2)

        # 6.5 唤醒度（Arousal）昼夜稳态回归 + 热度推升（区分兴奋上头 vs 平静 vs 慵懒）
        arousal_f = float(state.get("arousal", 54.0))
        if 23 <= hour or hour < 7:
            arousal_target = 30.0
        elif 12 <= hour < 14:
            arousal_target = 44.0
        elif 19 <= hour < 23:
            arousal_target = 60.0
        else:
            arousal_target = 56.0
        if anxiety >= 55.0:
            arousal_target += 10.0
        elif energy_f < 35.0:
            arousal_target -= 14.0
        recent_15m = sum(1 for t in (state.get("recent_chat_ts") or []) if now_ts - float(t) <= 900.0)
        arousal_target = max(18.0, min(88.0, arousal_target + min(18.0, recent_15m * 3.5)))
        arousal_pull = min(0.75, elapsed_hours * 0.35)
        arousal_f = arousal_f + (arousal_target - arousal_f) * arousal_pull
        state["arousal"] = round(max(15.0, min(95.0, arousal_f)), 2)

    # 7. 热闹散场反差脉冲（Post-Crowd Empty Echo）：刚热聊 >=4 轮后突然冷场 25~90 分钟
    recent_chats = [float(t) for t in (state.get("recent_chat_ts") or []) if now_ts - float(t) <= 5400.0]
    state["recent_chat_ts"] = recent_chats[-20:]
    if not is_sleep_window and len(recent_chats) >= 4:
        newest_chat = max(recent_chats)
        silence_min = (now_ts - newest_chat) / 60.0
        # 统计最新一条聊天前 20 分钟内的热聊密度
        burst_cnt = sum(1 for t in recent_chats if 0.0 <= (newest_chat - t) <= 1200.0)
        last_drop = float(state.get("post_crowd_triggered_ts") or 0.0)
        if burst_cnt >= 4 and 25.0 <= silence_min <= 90.0 and (now_ts - last_drop >= 3 * 3600):
            loneliness = min(90.0, loneliness + random.uniform(8.0, 13.0))
            anxiety = min(86.0, anxiety + random.uniform(4.0, 7.0))
            state["post_crowd_triggered_ts"] = now_ts
            _add_emotional_trigger(state, "群里大家", "刚才还热热闹闹的，突然一下子全散了有点空落落", kind="cold", now=dt)

    # 8. 主动冒泡被晾着（期待落空机制）：主动发完冒泡 18~60 分钟没人接茬
    pending = state.get("pending_proactive")
    if isinstance(pending, dict) and not pending.get("checked"):
        p_ts = float(pending.get("ts", 0.0))
        wait_min = (now_ts - p_ts) / 60.0
        if 18.0 <= wait_min <= 60.0:
            pending["checked"] = True
            state["pending_proactive"] = pending
            anxiety = min(88.0, anxiety + 9.0)
            loneliness = min(90.0, loneliness + 7.0)
            _add_emotional_trigger(state, "群聊", "刚才主动在群里冒了个泡，结果半天没人接茬，有点小尴尬", kind="cold", now=dt)
            if len(state.get("worries") or []) < 5:
                _append_worry(state, "刚才主动冒了个泡结果冷场了，是不是我说的话太无聊啦", now=dt)
        elif wait_min > 60.0:
            state["pending_proactive"] = None

    # 9. 旧心事自然释怀（支持清到 0 条：心情平稳且安心时超过 18 小时淡去，超 48 小时无论如何自然翻篇）
    worries = state.get("worries") or []
    if worries:
        oldest = worries[0]
        age_sec = (now_ts - float(oldest["ts"])) if (isinstance(oldest, dict) and oldest.get("ts")) else 999999.0
        if age_sec >= 48 * 3600 or (age_sec >= 18 * 3600 and int(state.get("mood", 75)) >= 76 and anxiety <= 24.0):
            state["worries"] = worries[1:]

    state["anxiety"] = round(max(0.0, min(100.0, anxiety)), 2)
    state["loneliness"] = round(max(0.0, min(100.0, loneliness)), 2)
    state["vitals_updated_ts"] = now_ts
    return int(round(state["anxiety"])), int(round(state["loneliness"]))


def get_life_state(now: datetime | None = None) -> dict:
    """获取当日生命与多维情感状态；跨天保留 35% 心情余温、30% 不安衔接，生成睡醒回响，带 18% 敏感日概率。"""
    dt = now or datetime.now()
    now_ts = dt.timestamp()
    today = dt.strftime("%Y-%m-%d")
    state = _load_raw_state()
    dirty = _ensure_compat_fields(state, now_ts)

    if state.get("date") != today:
        prev_mood = int(round(float(state.get("mood", 72))))
        prev_anxiety = float(state.get("anxiety", 18.0))
        prev_lone = float(state.get("loneliness", 15.0))
        prev_triggers = list(state.get("emotional_triggers") or [])

        is_sensitive_day = random.random() < 0.18  # 18% 概率触发莫名低气压/敏感日
        if is_sensitive_day:
            day_baseline = round(random.uniform(46.0, 54.0), 1)
            base_mood = random.randint(42, 54)
            day_tag = "莫名低气压/敏感日"
            init_anxiety = round(min(75.0, max(28.0, prev_anxiety * 0.30 + random.randint(26, 40))), 2)
        else:
            day_baseline = round(random.uniform(66.0, 73.0), 1)
            base_mood = random.randint(62, 76)
            day_tag = "寻常一天"
            init_anxiety = round(max(14.0, min(55.0, prev_anxiety * 0.30 + random.randint(10, 22))), 2)

        # 保留昨日 35% 情绪余温（围绕真实人类基线 44~78 起步，不再一醒来就 90 亢奋）
        new_mood = round(max(30.0, min(80.0, prev_mood * 0.35 + base_mood * 0.65)), 2)

        # 生成「睡一觉后的轻轻回响」，打通早安聊天与当天 QQ 空间素材
        echo = ""
        if prev_anxiety >= 50.0 or any(t.get("kind") in ("hurt", "cold") for t in prev_triggers):
            echo = "昨晚睡前心里还乱糟糟的，睡了一觉起来好像消化掉大半了，但还是有点想找人说说话"
        elif prev_lone >= 55.0:
            echo = "昨天安静了挺久有点孤单，今天醒来突然很想热热闹闹聊会儿天"
        elif prev_mood >= 82 and any(t.get("kind") == "warm" for t in prev_triggers):
            echo = "昨天被哄得暖呼呼的，今天醒来心情底色都还是甜的"
        elif is_sensitive_day:
            echo = "今天醒来莫名有点低气压，也没什么大事，就是想慢吞吞发会儿呆"

        state["date"] = today
        state["mood"] = new_mood
        state["mood_baseline"] = day_baseline
        state["last_pos_mood_ts"] = 0.0
        state["mood_label"] = _mood_label(int(round(new_mood)))
        state["is_sensitive_day"] = is_sensitive_day
        state["tide_phase"] = round(random.uniform(0.0, 2.0 * math.pi), 3)
        state["overnight_echo"] = echo
        state["custom_emotion"] = "有点莫名低落" if is_sensitive_day else ""
        state["custom_emotion_expire_ts"] = (now_ts + 3 * 3600) if is_sensitive_day else 0.0
        state["energy"] = random.randint(78, 94) if not is_sensitive_day else random.randint(62, 78)
        state["energy_updated_ts"] = now_ts
        state["anxiety"] = init_anxiety
        state["loneliness"] = round(max(12.0, prev_lone * 0.50), 2)
        state["vitals_updated_ts"] = now_ts
        state["recent_heavy_ts"] = []
        state["recent_chat_ts"] = []
        state["pending_proactive"] = None
        state["emotional_triggers"] = []
        state["mood_notes"] = [
            f"[{dt.strftime('%H:%M')}] 新的一天({day_tag}，保留昨日余温 {prev_mood})，初始心情 {new_mood}/100，不安 {int(round(init_anxiety))}/100"
            + (f" | 睡醒回响：{echo}" if echo else "")
        ]
        state["worries"] = (state.get("worries") or [])[-5:]
        state.setdefault("groups", {})
        _save_raw_state(state)
    elif dirty:
        _save_raw_state(state)

    return state


def compute_energy_cap(state: dict, now: datetime | None = None) -> tuple[int, int, str]:
    """
    计算情绪与昼夜共同决定的动态精力上限：
    返回 (有效上限 cap, 昼夜基准上限 base_cap, 情绪影响说明 reason)。
    - 白天/晚间常规基准 100；午休 90；深夜睡梦/准备休息 60
    - 心情高涨 (>=82) 肾上腺素加成上限 +5（最高 110）
    - 心情低落 (<60)、高不安 (>35)、高孤单 (>45)、敏感日会明显压低精力上限（最低保底 35）
    """
    dt = now or datetime.now()
    hour = dt.hour
    if hour >= 23 or hour < 7:
        base_cap = 60
    elif 12 <= hour < 14:
        base_cap = 90
    else:
        base_cap = 100

    mood = float(state.get("mood", 75.0))
    anxiety = float(state.get("anxiety", 18.0))
    loneliness = float(state.get("loneliness", 15.0))
    is_sensitive = bool(state.get("is_sensitive_day", False))

    delta = 0.0
    reasons: list[str] = []
    if mood >= 82.0 and anxiety < 30.0:
        delta += 5.0
        reasons.append("好心情提神")
    elif mood < 60.0:
        drop = (60.0 - mood) * 0.55
        delta -= drop
        reasons.append("心情低落压低上限")

    if anxiety > 35.0:
        drop = (anxiety - 35.0) * 0.35
        delta -= drop
        reasons.append("心神不安内耗")

    if loneliness > 45.0:
        drop = (loneliness - 45.0) * 0.20
        delta -= drop
        reasons.append("孤单没劲")

    if is_sensitive:
        delta -= 8.0
        reasons.append("敏感日易累")

    cap = int(round(max(35.0, min(110.0, base_cap + delta))))
    reason_str = "、".join(reasons[:2]) if reasons else ""
    return cap, base_cap, reason_str


def _energy_label(energy: int, cap: int) -> str:
    ratio = energy / max(1, cap)
    if ratio >= 0.80:
        return "元气充沛"
    if ratio >= 0.55:
        return "状态还行"
    if ratio >= 0.35:
        return "有点小累"
    if ratio >= 0.18:
        return "精力见底"
    return "彻底没电"


def _recover_energy(state: dict, now: datetime | None = None) -> int:
    """
    随时间平滑恢复精力（float 精度累加，不丢尾数）：
    - 基础速率：常规 0.22/分钟（约 4.5 分钟 +1），午休/深夜睡眠 0.40/分钟
    - 情绪调节恢复速率：心情好且放松 ×1.25；心情低落或高不安 ×0.65；敏感日 ×0.85
    - 若当前精力高于动态上限 cap，平滑向 cap 回落
    """
    dt = now or datetime.now()
    now_ts = dt.timestamp()
    hour = dt.hour
    cap, _, _ = compute_energy_cap(state, now=dt)
    state["energy_cap"] = cap

    energy_f = float(state.get("energy", 85.0))
    last_ts = float(state.get("energy_updated_ts", now_ts))
    elapsed_min = min(240.0, max(0.0, (now_ts - last_ts) / 60.0))

    if elapsed_min > 0.0:
        base_rate = 0.40 if (hour < 7 or 12 <= hour < 14) else 0.22
        mood = float(state.get("mood", 75.0))
        anxiety = float(state.get("anxiety", 18.0))
        mult = 1.0
        if mood >= 80.0 and anxiety < 30.0:
            mult *= 1.25
        elif mood < 55.0 or anxiety >= 55.0:
            mult *= 0.65
        if state.get("is_sensitive_day"):
            mult *= 0.85

        if energy_f < cap:
            energy_f = min(float(cap), energy_f + elapsed_min * base_rate * mult)
        elif energy_f > cap:
            # 高于新上限时平滑回落（每分钟 -0.6，最多不超过 cap+8）
            energy_f = max(float(cap), min(float(cap + 8), energy_f - elapsed_min * 0.6))

        state["energy"] = round(max(0.0, energy_f), 2)
        state["energy_updated_ts"] = now_ts
    elif energy_f > cap + 8:
        energy_f = float(cap + 8)
        state["energy"] = round(energy_f, 2)

    recent = [float(t) for t in (state.get("recent_heavy_ts") or []) if now_ts - float(t) <= 900.0]
    state["recent_heavy_ts"] = recent[-10:]
    evts = [
        e for e in (state.get("recent_energy_events") or [])
        if isinstance(e, dict) and (now_ts - float(e.get("ts", 0)) <= 3600.0)
    ]
    state["recent_energy_events"] = evts[-6:]
    return int(round(float(state.get("energy", 85.0))))


def _get_owner_qq() -> int:
    try:
        cfg_path = os.path.join(os.path.dirname(DATA_DIR), "active_brain.json")
        if os.path.exists(cfg_path):
            with open(cfg_path, "r", encoding="utf-8") as f:
                return int(json.load(f).get("owner_qq") or 0)
    except Exception:
        pass
    return 0


def _is_owner_initiated_task(now_ts: float | None = None) -> bool:
    """检查当前正在执行的任务（active_task.json）是否由主人发起。"""
    try:
        task_path = os.path.join(DATA_DIR, "active_task.json")
        if not os.path.exists(task_path):
            return False
        with open(task_path, "r", encoding="utf-8") as f:
            t = json.load(f)
        if not isinstance(t, dict):
            return False
        owner_qq = _get_owner_qq()
        init_qq = int(t.get("initiator_qq") or 0)
        if init_qq != owner_qq:
            return False
        ts = now_ts if now_ts is not None else time.time()
        start_ts = float(t.get("start_ts") or 0.0)
        ttl = max(float(t.get("ttl_sec") or 0.0), 600.0)
        return bool(t.get("running")) or (start_ts > 0 and (ts - start_ts) <= ttl)
    except Exception:
        return False


def consume_energy(action: str, detail: str = "", is_owner: bool | None = None, now: datetime | None = None) -> dict:
    """
    真实动作（语音/唱歌/作画/做动图/生成视频/看视频）消耗精力：
    - 主人（Owner）发起的指令一律免扣精力
    - 情绪会动态影响实际消耗倍率（心情好干活更省力 ×0.85；心情低落或高不安硬撑更费神 ×1.25）
    - 精力被榨干到低水位（<30）时，反过来给心情带来轻微疲劳感下压
    """
    dt = now or datetime.now()
    now_ts = dt.timestamp()
    state = get_life_state(now=dt)
    _recover_energy(state, now=dt)

    act_key = (action or "heavy_other").strip().lower()
    label = _ENERGY_ACTION_LABELS.get(act_key, "干活")
    cap = int(state.get("energy_cap", 100))
    cur_e = int(round(float(state.get("energy", 85.0))))

    owner_exempt = bool(is_owner) if is_owner is not None else _is_owner_initiated_task(now_ts=now_ts)
    if owner_exempt:
        return {
            "action": act_key,
            "label": label,
            "cost": 0,
            "owner_exempt": True,
            "energy": cur_e,
            "energy_cap": cap,
            "energy_label": _energy_label(cur_e, cap),
        }

    base_cost = float(ENERGY_COSTS.get(act_key, ENERGY_COSTS["heavy_other"]))

    mood = float(state.get("mood", 75.0))
    anxiety = float(state.get("anxiety", 18.0))
    cost_mult = 1.0
    if mood >= 82.0 and anxiety < 30.0:
        cost_mult = 0.85
    elif mood < 55.0 or anxiety >= 55.0:
        cost_mult = 1.25
    if state.get("is_sensitive_day"):
        cost_mult *= 1.10

    actual_cost = max(1.0, round(base_cost * cost_mult, 1))
    before_e = float(state.get("energy", 85.0))
    after_e = max(0.0, round(before_e - actual_cost, 2))
    state["energy"] = after_e
    state["energy_updated_ts"] = now_ts

    # 记录消耗明细与近 15 分钟重活计数
    evts = list(state.get("recent_energy_events") or [])
    evts.append({
        "ts": round(now_ts, 1),
        "time": dt.strftime("%H:%M"),
        "action": act_key,
        "label": label,
        "cost": int(round(actual_cost)),
        "detail": (detail or "").strip()[:30],
    })
    state["recent_energy_events"] = evts[-6:]

    if base_cost >= 10.0:
        recent_heavy = list(state.get("recent_heavy_ts") or [])
        recent_heavy.append(now_ts)
        state["recent_heavy_ts"] = recent_heavy[-10:]

    # 精力见底时的疲劳情绪反噬
    cap = int(state.get("energy_cap", 100))
    if after_e < max(20.0, cap * 0.25):
        state["mood"] = round(max(15.0, float(state.get("mood", 75.0)) - 1.5), 2)

    _save_raw_state(state)
    return {
        "action": act_key,
        "label": label,
        "cost": int(round(actual_cost)),
        "energy": int(round(after_e)),
        "energy_cap": cap,
        "energy_label": _energy_label(int(round(after_e)), cap),
    }


def _load_group_members() -> dict:
    if os.path.exists(GROUP_MEMBERS_FILE):
        try:
            with open(GROUP_MEMBERS_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    return loaded
        except Exception:
            pass
    return {}


def _save_group_members(data: dict) -> None:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp_path = f"{GROUP_MEMBERS_FILE}.{os.getpid()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, GROUP_MEMBERS_FILE)
    except Exception:
        pass


def get_familiarity_stage(interactions: int) -> str:
    """按累计有效对话轮次自动划分熟悉度阶段。"""
    n = max(0, int(interactions or 0))
    if n >= 50:
        return "群里老铁"
    if n >= 20:
        return "老熟人"
    if n >= 8:
        return "熟络"
    if n >= 3:
        return "眼熟"
    return "初识"


def bump_member_interaction(user_id: int, sender_name: str = "") -> dict:
    """累计某位群友与星辉的有效对话轮次，并判断是否到了渐进微调印象的节点（第3轮起，之后每满5轮提示一次）。"""
    data = _load_group_members()
    uid = str(user_id)
    entry = data.get(uid)
    if not isinstance(entry, dict):
        entry = {}
    clean_name = (sender_name or "").strip()
    if clean_name and clean_name not in (uid, "未知用户", "群友"):
        entry["nickname"] = clean_name
    interactions = int(entry.get("interactions", 0)) + 1
    entry["interactions"] = interactions
    entry["last_interact_date"] = datetime.now().strftime("%Y-%m-%d")
    stage = get_familiarity_stage(interactions)
    entry["stage"] = stage
    data[uid] = entry
    _save_group_members(data)

    imp_turn = int(entry.get("impression_turn", 0))
    has_traits = bool(str(entry.get("traits") or "").strip())
    # 满 3 轮首次成印象，或距上次更新印象又聊满 5 轮时触发微调提示
    should_refresh = (interactions >= 3 and not has_traits and (interactions - imp_turn) >= 3) or (
        interactions >= 3 and (interactions - imp_turn) >= 5
    )
    return {
        "uid": uid,
        "interactions": interactions,
        "stage": stage,
        "traits": str(entry.get("traits") or "").strip(),
        "caution_note": str(entry.get("caution_note") or "").strip(),
        "is_ai": bool(entry.get("is_ai")),
        "violation_score": int(entry.get("violation_score", 0)),
        "friend_blacklisted": bool(entry.get("friend_blacklisted")),
        "impression_log": list(entry.get("impression_log") or []),
        "should_refresh_impression": should_refresh,
        "entry": entry,
    }


def update_member_impression(user_id: int, impression: str, sender_name: str = "") -> dict:
    """渐进更新对某位群友的印象：保留历史演变轨迹（最多 6 条），不抹除 is_ai 等固定身份标记。"""
    clean_imp = " ".join(str(impression or "").strip().split())
    if not clean_imp:
        return {"ok": False, "reason": "empty_impression"}
    if len(clean_imp) > 100:
        clean_imp = clean_imp[:99] + "…"

    data = _load_group_members()
    uid = str(user_id)
    entry = data.get(uid)
    if not isinstance(entry, dict):
        entry = {}
    clean_name = (sender_name or "").strip()
    if clean_name and clean_name not in (uid, "未知用户", "群友"):
        entry["nickname"] = clean_name

    interactions = max(1, int(entry.get("interactions", 0)))
    entry["interactions"] = interactions
    entry["stage"] = get_familiarity_stage(interactions)

    old_traits = str(entry.get("traits") or "").strip()
    log_list = entry.get("impression_log")
    if not isinstance(log_list, list):
        log_list = []
    # 如果之前有旧印象且历史日志里还没存过，先把最初印象收进演变轨迹（轻量双时态：记录失效日）
    today = datetime.now().strftime("%Y-%m-%d")
    if old_traits and (not log_list or str(log_list[-1].get("note") or "").strip() != old_traits):
        log_list.append({
            "date": entry.get("impression_date") or today,
            "valid_from": entry.get("impression_date") or today,
            "superseded_at": today if old_traits != clean_imp else "",
            "turn": int(entry.get("impression_turn", max(1, interactions - 1))),
            "note": old_traits,
        })
    elif log_list and str(log_list[-1].get("note") or "").strip() != clean_imp:
        log_list[-1]["superseded_at"] = today

    if not log_list or str(log_list[-1].get("note") or "").strip() != clean_imp:
        log_list.append({
            "date": today,
            "valid_from": today,
            "superseded_at": "",
            "turn": interactions,
            "note": clean_imp,
        })
    entry["impression_log"] = log_list[-6:]
    entry["traits"] = clean_imp
    entry["impression_turn"] = interactions
    entry["impression_date"] = today

    data[uid] = entry
    _save_group_members(data)
    return {
        "ok": True,
        "uid": uid,
        "interactions": interactions,
        "stage": entry["stage"],
        "traits": clean_imp,
        "history_len": len(entry["impression_log"]),
    }


FRIEND_VIOLATION_MAX_SCORE = 8
FRIEND_COOLDOWN_DAYS = 3


def is_friend_blacklisted(user_id: int) -> tuple[bool, str]:
    """检查某 QQ 号是否处于删好友后的 3 天冷却期；到期后自动解除屏蔽并清零违规分。"""
    data = _load_group_members()
    uid = str(user_id)
    entry = data.get(uid)
    if not isinstance(entry, dict) or not entry.get("friend_blacklisted"):
        return False, ""
    until_ts = float(entry.get("blacklist_until_ts") or 0.0)
    now_ts = time.time()
    if until_ts > 0.0 and now_ts >= until_ts:
        entry["friend_blacklisted"] = False
        entry["blacklist_until_ts"] = 0.0
        entry["violation_score"] = 0
        entry["blacklist_reason"] = ""
        data[uid] = entry
        _save_group_members(data)
        return False, ""
    reason = str(entry.get("blacklist_reason") or "曾触碰红线被删好友")
    if until_ts > now_ts:
        rem_h = max(1, int(round((until_ts - now_ts) / 3600.0)))
        rem_str = f"{rem_h // 24}天{rem_h % 24}小时" if rem_h >= 24 else f"{rem_h}小时"
        return True, f"{reason}（3天冷却期剩余约{rem_str}）"
    return True, reason


def unblacklist_friend(user_id: int) -> bool:
    """由主人主动解封某 QQ 号的好友黑名单并清零违规分。"""
    data = _load_group_members()
    uid = str(user_id)
    entry = data.get(uid)
    if not isinstance(entry, dict):
        return False
    entry["friend_blacklisted"] = False
    entry["violation_score"] = 0
    entry["blacklist_reason"] = ""
    data[uid] = entry
    _save_group_members(data)
    return True


PRIVATE_5H_WINDOW_SEC = 5 * 3600
PRIVATE_5H_MAX_REPLIES = 10
_ACTIVE_BRAIN_FILE = str(xc.CONFIG)


def _is_private_5h_exempt(user_id: int, owner_qq: int = _get_owner_qq()) -> bool:
    """检查某 QQ 号是否免受私聊 5 小时限额（主人 + active_brain.json 中 private_5h_exempt_qqs 白名单）。"""
    uid_int = int(user_id)
    if uid_int == int(owner_qq):
        return True
    try:
        if os.path.exists(_ACTIVE_BRAIN_FILE):
            with open(_ACTIVE_BRAIN_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            exempt = cfg.get("private_5h_exempt_qqs") or []
            return any(int(x) == uid_int for x in exempt if str(x).strip().isdigit())
    except Exception:
        pass
    return False


def _format_remaining_zh(remaining_sec: float) -> str:
    rem_min = max(1, int(round(max(1.0, remaining_sec) / 60.0)))
    if rem_min >= 60:
        h, m = divmod(rem_min, 60)
        return f"{h}小时{m}分钟" if m > 0 else f"{h}小时"
    return f"{rem_min}分钟"


def record_private_reply(user_id: int, owner_qq: int = _get_owner_qq(), now_ts: float | None = None) -> dict:
    """
    记录一次对非主人 QQ 的私聊回复（每 5 小时窗口最多 10 次）。
    主人永久豁免；满额时仅记账不额外提醒。
    """
    if _is_private_5h_exempt(user_id, owner_qq):
        return {"exempt": True, "count": 0, "limit": PRIVATE_5H_MAX_REPLIES, "limited": False}

    now = float(now_ts) if now_ts is not None else time.time()
    data = _load_group_members()
    uid = str(int(user_id))
    entry = data.get(uid)
    if not isinstance(entry, dict):
        entry = {}

    win_start = float(entry.get("private_5h_window_start") or 0.0)
    count = int(entry.get("private_5h_count") or 0)

    if win_start <= 0.0 or (now - win_start) >= PRIVATE_5H_WINDOW_SEC:
        win_start = now
        count = 1
        entry["private_5h_notified"] = False
    else:
        count += 1

    entry["private_5h_window_start"] = round(win_start, 1)
    entry["private_5h_count"] = count
    data[uid] = entry
    _save_group_members(data)

    remaining_sec = max(0.0, (win_start + PRIVATE_5H_WINDOW_SEC) - now)
    return {
        "exempt": False,
        "count": count,
        "limit": PRIVATE_5H_MAX_REPLIES,
        "limited": count >= PRIVATE_5H_MAX_REPLIES,
        "window_start": win_start,
        "remaining_sec": remaining_sec,
        "remaining_text": _format_remaining_zh(remaining_sec) if remaining_sec > 0 else "0分钟",
    }


def check_private_5h_limit(
    user_id: int,
    owner_qq: int = _get_owner_qq(),
    consume_notify: bool = True,
    now_ts: float | None = None,
) -> dict:
    """
    检查非主人私聊是否处于 5h/10次 回复冷却期：
    - 窗口到期自动清零重置（冷却期内消息已被丢弃，不会补传给大脑）。
    - 已达上限且仍在 5h 内：首次来信返回 should_notify=True（若 consume_notify=True 则原子置位），
      之后整个冷却期内均返回 should_notify=False（直接装死，0 Token）。
    """
    if _is_private_5h_exempt(user_id, owner_qq):
        return {"exempt": True, "limited": False, "should_notify": False, "count": 0, "limit": PRIVATE_5H_MAX_REPLIES, "remaining_sec": 0.0, "remaining_text": ""}

    now = float(now_ts) if now_ts is not None else time.time()
    data = _load_group_members()
    uid = str(int(user_id))
    entry = data.get(uid)
    if not isinstance(entry, dict):
        return {"exempt": False, "limited": False, "should_notify": False, "count": 0, "limit": PRIVATE_5H_MAX_REPLIES, "remaining_sec": 0.0, "remaining_text": ""}

    win_start = float(entry.get("private_5h_window_start") or 0.0)
    count = int(entry.get("private_5h_count") or 0)
    notified = bool(entry.get("private_5h_notified", False))

    if win_start > 0.0 and (now - win_start) >= PRIVATE_5H_WINDOW_SEC:
        entry["private_5h_window_start"] = 0.0
        entry["private_5h_count"] = 0
        entry["private_5h_notified"] = False
        data[uid] = entry
        _save_group_members(data)
        return {"exempt": False, "limited": False, "should_notify": False, "count": 0, "limit": PRIVATE_5H_MAX_REPLIES, "remaining_sec": 0.0, "remaining_text": ""}

    if count < PRIVATE_5H_MAX_REPLIES or win_start <= 0.0:
        rem = max(0.0, (win_start + PRIVATE_5H_WINDOW_SEC) - now) if win_start > 0.0 else 0.0
        return {
            "exempt": False,
            "limited": False,
            "should_notify": False,
            "count": count,
            "limit": PRIVATE_5H_MAX_REPLIES,
            "remaining_sec": rem,
            "remaining_text": _format_remaining_zh(rem) if rem > 0 else "",
        }

    remaining_sec = max(1.0, (win_start + PRIVATE_5H_WINDOW_SEC) - now)
    should_notify = not notified
    if should_notify and consume_notify:
        entry["private_5h_notified"] = True
        data[uid] = entry
        _save_group_members(data)

    return {
        "exempt": False,
        "limited": True,
        "should_notify": should_notify,
        "count": count,
        "limit": PRIVATE_5H_MAX_REPLIES,
        "remaining_sec": remaining_sec,
        "remaining_text": _format_remaining_zh(remaining_sec),
    }


def consume_private_5h_quota(
    user_id: int,
    owner_qq: int = _get_owner_qq(),
    consume_notify: bool = True,
    now_ts: float | None = None,
) -> dict:
    """
    在网关放行非主人私聊进入大脑前原子扣减 1 次 5h 配额（单点记账，消除并发超发、静默白嫖与跨进程写冲突）：
    - 主人永久豁免；
    - 窗口未开启或已满 5h：自动开启新窗口并记为 1/10，返回 limited=False；
    - 窗口内未满 10 次（count < 10）：原子 +1 并落盘，返回 limited=False（满第 10 次时不提醒）；
    - 窗口内已满 10 次（count >= 10）：拦截返回 limited=True，首次超额且 consume_notify=True 时置位 should_notify=True。
    """
    if _is_private_5h_exempt(user_id, owner_qq):
        return {"exempt": True, "limited": False, "should_notify": False, "count": 0, "limit": PRIVATE_5H_MAX_REPLIES, "remaining_sec": 0.0, "remaining_text": ""}

    now = float(now_ts) if now_ts is not None else time.time()
    data = _load_group_members()
    uid = str(int(user_id))
    entry = data.get(uid)
    if not isinstance(entry, dict):
        entry = {}

    win_start = float(entry.get("private_5h_window_start") or 0.0)
    count = int(entry.get("private_5h_count") or 0)
    notified = bool(entry.get("private_5h_notified", False))

    if win_start <= 0.0 or (now - win_start) >= PRIVATE_5H_WINDOW_SEC:
        entry["private_5h_window_start"] = round(now, 1)
        entry["private_5h_count"] = 1
        entry["private_5h_notified"] = False
        data[uid] = entry
        _save_group_members(data)
        return {
            "exempt": False,
            "limited": False,
            "should_notify": False,
            "count": 1,
            "limit": PRIVATE_5H_MAX_REPLIES,
            "remaining_sec": float(PRIVATE_5H_WINDOW_SEC),
            "remaining_text": _format_remaining_zh(float(PRIVATE_5H_WINDOW_SEC)),
        }

    remaining_sec = max(1.0, (win_start + PRIVATE_5H_WINDOW_SEC) - now)
    if count < PRIVATE_5H_MAX_REPLIES:
        count += 1
        entry["private_5h_count"] = count
        data[uid] = entry
        _save_group_members(data)
        return {
            "exempt": False,
            "limited": False,
            "should_notify": False,
            "count": count,
            "limit": PRIVATE_5H_MAX_REPLIES,
            "remaining_sec": remaining_sec,
            "remaining_text": _format_remaining_zh(remaining_sec),
        }

    should_notify = not notified
    if should_notify and consume_notify:
        entry["private_5h_notified"] = True
        data[uid] = entry
        _save_group_members(data)

    return {
        "exempt": False,
        "limited": True,
        "should_notify": should_notify,
        "count": count,
        "limit": PRIVATE_5H_MAX_REPLIES,
        "remaining_sec": remaining_sec,
        "remaining_text": _format_remaining_zh(remaining_sec),
    }


def reset_private_5h_limit(user_id: int) -> bool:
    """手动重置某 QQ 号的私聊 5h 回复限额。"""
    data = _load_group_members()
    uid = str(int(user_id))
    entry = data.get(uid)
    if not isinstance(entry, dict):
        return False
    entry["private_5h_window_start"] = 0.0
    entry["private_5h_count"] = 0
    entry["private_5h_notified"] = False
    data[uid] = entry
    _save_group_members(data)
    return True


def record_friend_violation(
    user_id: int,
    weight: int,
    reason: str = "",
    sender_name: str = "",
    owner_qq: int = _get_owner_qq(),
) -> dict:
    """
    好友违规按权重分级计分（满分 8 分）：
    - 1~3 分：remind（口头提醒）
    - 4~7 分：criticize（严厉批评 + 最后通牒）
    - >=8 分：delete（删除好友 + 自动写入拒加黑名单）
    唯一最高权限主人永久豁免。
    """
    if int(user_id) == int(owner_qq):
        return {"ok": False, "exempt": True, "action": "none", "total_score": 0, "max_score": FRIEND_VIOLATION_MAX_SCORE}

    w = max(1, min(FRIEND_VIOLATION_MAX_SCORE, int(weight or 1)))
    clean_reason = (reason or "不当言行").strip()[:100]
    data = _load_group_members()
    uid = str(user_id)
    entry = data.get(uid)
    if not isinstance(entry, dict):
        entry = {}

    clean_name = (sender_name or "").strip()
    if clean_name and clean_name not in (uid, "未知用户", "群友"):
        entry["nickname"] = clean_name

    old_score = int(entry.get("violation_score", 0))
    new_score = old_score + w
    entry["violation_score"] = new_score

    vlog = entry.get("violation_log")
    if not isinstance(vlog, list):
        vlog = []
    vlog.append({
        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "weight": w,
        "total": new_score,
        "reason": clean_reason,
    })
    entry["violation_log"] = vlog[-10:]

    # 同步扣减好感度
    cur_aff = int(entry.get("affinity", 50))
    entry["affinity"] = max(0, cur_aff - min(18, w * 3))

    if new_score >= FRIEND_VIOLATION_MAX_SCORE:
        action = "delete"
        entry["friend_blacklisted"] = True
        entry["blacklisted_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        entry["blacklist_until_ts"] = round(time.time() + FRIEND_COOLDOWN_DAYS * 86400, 1)
        entry["blacklist_reason"] = clean_reason
    elif new_score >= 4:
        action = "criticize"
    else:
        action = "remind"

    data[uid] = entry
    _save_group_members(data)
    return {
        "ok": True,
        "uid": uid,
        "nickname": str(entry.get("nickname") or uid),
        "weight": w,
        "old_score": old_score,
        "total_score": new_score,
        "max_score": FRIEND_VIOLATION_MAX_SCORE,
        "action": action,
        "reason": clean_reason,
        "blacklisted": bool(entry.get("friend_blacklisted")),
    }


def _update_member_affinity(user_id: int, delta: int, sender_name: str = "") -> int:
    """更新并返回群友在 group_members.json 中的好感度 (0-100)，带每日变化上限 (+5 / -6) 实现细水长流慢慢变化。"""
    data = _load_group_members()
    uid = str(user_id)
    entry = data.get(uid)
    if not isinstance(entry, dict):
        entry = {}
    changed = False
    clean_name = (sender_name or "").strip()
    if clean_name and clean_name not in (uid, "未知用户", "群友"):
        if (entry.get("nickname") or "").strip() != clean_name:
            entry["nickname"] = clean_name
            changed = True
    aff = int(entry.get("affinity", 50))
    today = datetime.now().strftime("%Y-%m-%d")
    if entry.get("aff_date") != today:
        entry["aff_date"] = today
        entry["aff_today_delta"] = 0
    today_delta = int(entry.get("aff_today_delta", 0))

    if delta != 0:
        if delta > 0:
            allowed = max(0, 5 - today_delta)
            eff_delta = min(delta, allowed)
        else:
            allowed = max(0, 6 + today_delta)
            eff_delta = -min(abs(delta), allowed)
        if eff_delta != 0:
            aff = max(0, min(100, aff + eff_delta))
            entry["affinity"] = aff
            entry["aff_today_delta"] = today_delta + eff_delta
            changed = True

    if changed:
        data[uid] = entry
        _save_group_members(data)
    return aff


def _apply_phase_drift(state: dict, now: datetime | None = None) -> None:
    """跨入新的昼夜作息阶段时，产生轻柔微幅心情波动 (-2 ~ +2)；绝不洗白未过期的细腻自定义心境！"""
    dt = now or datetime.now()
    now_ts = dt.timestamp()
    phase, _ = get_circadian_phase(dt.hour)
    last_phase = state.get("last_phase")
    if last_phase == phase:
        return
    state["last_phase"] = phase
    if not last_phase:
        return
    drift_map = {
        "清晨苏醒": random.randint(-1, 1),
        "上午清醒活跃": random.randint(1, 2),
        "午间干饭/午休": random.randint(-1, 1),
        "下午摸鱼日常": random.randint(-1, 1),
        "晚间活跃": random.randint(1, 2),
        "深夜准备休息": random.randint(-2, -1),
        "深夜睡梦中": random.randint(-2, -1),
    }
    delta = drift_map.get(phase, 0)
    if delta != 0:
        old_mood = int(state.get("mood", 75))
        new_mood = max(15, min(100, old_mood + delta))
        state["mood"] = new_mood
        state["mood_label"] = _effective_mood_label(state, now_ts=now_ts)
        notes = state.setdefault("mood_notes", [])
        stamp = dt.strftime("%H:%M")
        sign = f"+{delta}" if delta >= 0 else str(delta)
        notes.append(f"[{stamp}] ({sign}) 昼夜节律切换至「{phase}」 -> {new_mood}/100")
        state["mood_notes"] = notes[-15:]


def record_autonomous_emotion(
    mood_delta: int = 0,
    aff_delta: int = 0,
    user_id: int | None = None,
    sender_name: str = "",
    reason: str = "",
    emotion: str = "",
    anxiety_delta: int = 0,
    worry: str = "",
    undercurrent: str = "",
    owner_qq: int = _get_owner_qq(),
) -> dict:
    """由星辉大脑结合完整语境自主调用：微调心情(-10~+10)、自由心境(2.5~4h有效)、复合暗涌情绪(4~6h有效)、焦虑(-10~+10)、心事本与群友好感度。"""
    now = datetime.now()
    now_ts = now.timestamp()
    state = get_life_state(now=now)
    _apply_phase_drift(state, now=now)
    _update_emotional_vitals(state, now=now)

    m_delta = max(-10, min(10, int(mood_delta or 0)))
    a_delta = max(-3, min(3, int(aff_delta or 0)))
    anx_delta = max(-10, min(10, int(anxiety_delta or 0)))
    clean_emo = (emotion or "").strip()[:24]
    clean_worry = (worry or "").strip()[:120]
    clean_undercurrent = (undercurrent or "").strip()[:48]
    is_owner = (user_id is not None and int(user_id) == int(owner_qq))

    # 情绪联动：明显受委屈/心情大跌时若未手动传 anxiety_delta，自动带动一丝不安并记因果碎片
    if anx_delta == 0 and m_delta <= -2:
        anx_delta = min(10, abs(m_delta) * 2)
    elif anx_delta == 0 and m_delta >= 3 and is_owner:
        # 被主人夸或帮主人搞定事 -> “被需要感”融化深层不安
        anx_delta = -min(8, m_delta * 2)

    changed = False
    if m_delta != 0 or clean_emo or anx_delta != 0 or clean_worry or clean_undercurrent:
        old_mood_f = float(state.get("mood", 68.0))
        eff_m_delta = float(m_delta)

        # 边际递减 S 型阻尼 + 5 分钟连续正加分防灌水冷却（彻底消灭天天 99~100 贴顶）
        if eff_m_delta > 0:
            last_pos = float(state.get("last_pos_mood_ts") or 0.0)
            if (now_ts - last_pos) < 300.0:
                eff_m_delta *= 0.45
            if old_mood_f >= 86.0:
                eff_m_delta = eff_m_delta * 0.22 if m_delta >= 4 else 0.0
            elif old_mood_f >= 76.0:
                eff_m_delta *= 0.50
            state["last_pos_mood_ts"] = now_ts
        elif eff_m_delta < 0 and old_mood_f <= 35.0:
            eff_m_delta *= 0.55

        new_mood_f = round(max(12.0, min(96.0, old_mood_f + eff_m_delta)), 2)
        new_mood = int(round(new_mood_f))
        state["mood"] = new_mood_f

        # 情绪显著起伏时同步推动唤醒度（兴奋/激动/受刺激 -> 唤醒度上升）
        arousal_bump = abs(m_delta) * 2.5 + max(0, anx_delta) * 1.5
        if arousal_bump > 0:
            old_arousal = float(state.get("arousal", 54.0))
            state["arousal"] = round(min(95.0, old_arousal + min(15.0, arousal_bump)), 2)

        if clean_emo:
            ttl_sec = random.uniform(2.5 * 3600, 4.0 * 3600)
            state["custom_emotion"] = clean_emo
            state["custom_emotion_expire_ts"] = now_ts + ttl_sec
        if clean_undercurrent:
            u_ttl = random.uniform(4.0 * 3600, 6.0 * 3600)
            state["undercurrent"] = clean_undercurrent
            state["undercurrent_expire_ts"] = now_ts + u_ttl
        state["mood_label"] = _effective_mood_label(state, now_ts=now_ts)

        if anx_delta != 0:
            old_anx = float(state.get("anxiety", 18.0))
            floor = 4.0 if is_owner else _anxiety_baseline(state) * 0.6
            new_anx = max(floor, min(100.0, old_anx + anx_delta)) if anx_delta < 0 else min(100.0, old_anx + anx_delta)
            state["anxiety"] = round(new_anx, 2)
            state["vitals_updated_ts"] = now_ts

        if clean_worry:
            _append_worry(state, clean_worry, now=now)

        # 自动写入情绪因果碎片 + 留白护栏计时
        who_tag = "主人" if is_owner else (sender_name or (f"群友{user_id}" if user_id else "日常"))
        if m_delta <= -2 or anx_delta >= 4:
            _add_emotional_trigger(state, who_tag, reason or f"心境变成「{clean_emo or '有点委屈'}」", kind="hurt", now=now)
            state["last_vulnerable_ts"] = now_ts
            # 明显受委屈或不安且未手写 --worry 时，自动把鲜活缘由记进心事本，避免心事本长期停滞
            if not clean_worry and reason and (m_delta <= -3 or anx_delta >= 5):
                _append_worry(state, reason, now=now)
        elif m_delta >= 2 and is_owner:
            _add_emotional_trigger(state, "主人", reason or "和主人聊得很开心、很有被需要感", kind="warm", now=now)

        notes = state.setdefault("mood_notes", [])
        stamp = now.strftime("%H:%M")
        parts = []
        if m_delta != 0:
            parts.append(f"心情{'+' if m_delta > 0 else ''}{m_delta}")
        if anx_delta != 0:
            parts.append(f"不安{'+' if anx_delta > 0 else ''}{anx_delta}")
        if clean_emo:
            parts.append(f"心境「{clean_emo}」")
        if clean_worry:
            parts.append("记下心事")
        summary = " / ".join(parts) if parts else "情绪感知"
        notes.append(f"[{stamp}] ({summary}) {reason or '自主语境感知'} -> 心情{new_mood}/100")
        state["mood_notes"] = notes[-15:]
        changed = True

    if changed:
        _save_raw_state(state)

    new_aff = None
    if user_id is not None and not is_owner:
        new_aff = _update_member_affinity(int(user_id), a_delta, sender_name=sender_name)
    elif is_owner:
        new_aff = 100

    return {
        "mood": int(state.get("mood", 75)),
        "mood_label": _effective_mood_label(state, now_ts=now_ts),
        "arousal": int(round(float(state.get("arousal", 54.0)))),
        "arousal_label": _arousal_label(int(round(float(state.get("arousal", 54.0))))),
        "anxiety": int(round(float(state.get("anxiety", 18.0)))),
        "loneliness": int(round(float(state.get("loneliness", 15.0)))),
        "affinity": new_aff,
        "worries_count": len(state.get("worries") or []),
    }


def get_emotion_snapshot(now: datetime | None = None) -> dict:
    """零延迟读取当前多维情感快照，供 shared_memory 情绪-语义双路检索使用。"""
    dt = now or datetime.now()
    now_ts = dt.timestamp()
    state = _load_raw_state()
    _ensure_compat_fields(state, now_ts)
    mood = int(round(float(state.get("mood", 70.0))))
    anxiety = int(round(float(state.get("anxiety", 18.0))))
    loneliness = int(round(float(state.get("loneliness", 15.0))))
    arousal = int(round(float(state.get("arousal", 54.0))))
    worries = [
        (w.get("text") if isinstance(w, dict) else str(w))
        for w in (state.get("worries") or [])[-3:]
    ]
    return {
        "mood": mood,
        "mood_label": _effective_mood_label(state, now_ts=now_ts),
        "anxiety": anxiety,
        "loneliness": loneliness,
        "arousal": arousal,
        "arousal_label": _arousal_label(arousal),
        "worries": [w for w in worries if w],
    }


def evaluate_group_interaction(
    user_id: int,
    sender_name: str,
    text: str,
    is_owner: bool,
    group_id: int | None = None,
    is_direct_call: bool = True,
) -> dict:
    """
    维护客观生理与活人感多维底盘：
    - 区分泛泛围观 vs 认真搭话 vs 主人陪伴（分阶段哄好，不一键清零）
    - 学习主人活跃时段 (owner_active_hours)
    - 记录热聊脉冲时间戳 (recent_chat_ts) & 解除主动冒泡等待 (pending_proactive)
    """
    now = datetime.now()
    now_ts = now.timestamp()
    state = get_life_state(now=now)
    _apply_phase_drift(state, now=now)
    energy = _recover_energy(state, now=now)
    anxiety, loneliness = _update_emotional_vitals(state, now=now)
    recent_heavy = state.get("recent_heavy_ts") or []
    lower_t = (text or "").lower().strip()
    baseline = _anxiety_baseline(state)

    # 记录热聊密度，用于后续“热闹散场反差”
    recent_chats = state.setdefault("recent_chat_ts", [])
    recent_chats.append(now_ts)
    state["recent_chat_ts"] = [float(t) for t in recent_chats if now_ts - float(t) <= 5400.0][-20:]

    # 若之前主动冒泡正在等人接茬，现在有人回话了 -> 解除等待并松一口气
    pending = state.get("pending_proactive")
    if isinstance(pending, dict) and group_id and int(pending.get("group_id", 0)) == int(group_id):
        state["pending_proactive"] = None
        state["anxiety"] = round(max(baseline * 0.7, float(state.get("anxiety", 18.0)) - 5.0), 2)
        state["loneliness"] = round(max(4.0, float(state.get("loneliness", 15.0)) - 6.0), 2)

    # 分阶段缓解孤单与不安（克制、真实、有惯性）
    if len(lower_t) >= 2:
        state["last_interaction_ts"] = now_ts
        cur_lone = float(state.get("loneliness", 15.0))
        cur_anx = float(state.get("anxiety", 18.0))

        if is_owner:
            # 记录主人活跃时段直方图
            h_key = str(now.hour)
            hist = state.setdefault("owner_active_hours", {})
            hist[h_key] = int(hist.get(h_key, 0)) + 1
            state["last_owner_chat_ts"] = now_ts

            # 分阶段哄好：高位时一次只缓解一部分，留出一点软乎乎的消化余韵；连聊几句才彻底回暖
            lone_drop = 11.0 if cur_lone >= 45.0 else 14.0
            anx_drop = 7.0 if cur_anx >= 45.0 else 5.0
            cur_lone = max(0.0, cur_lone - lone_drop)
            cur_anx = max(5.0, cur_anx - anx_drop)
        elif is_direct_call and len(lower_t) >= 8:
            # 群友认真找星辉长聊：缓解表面冷清，但保留 5 点底色余温；对心底不安只微安抚
            cur_lone = max(5.0, cur_lone - 6.5)
            cur_anx = max(baseline, cur_anx - 1.5)
        else:
            # 随机插话/短水群：只微弱冲淡一点冷清，绝不秒清零
            cur_lone = max(6.0, cur_lone - 3.0)
            cur_anx = max(baseline, cur_anx - 0.5)

        state["loneliness"] = round(cur_lone, 2)
        state["anxiety"] = round(cur_anx, 2)
        state["vitals_updated_ts"] = now_ts
        loneliness = int(round(cur_lone))
        anxiety = int(round(cur_anx))

    eff_label = _effective_mood_label(state, now_ts=now_ts)
    state["mood_label"] = eff_label
    energy_cap, base_cap, cap_reason = compute_energy_cap(state, now=now)
    state["energy_cap"] = energy_cap

    _save_raw_state(state)
    mood = int(round(float(state.get("mood", 75))))
    heavy_cnt = len(state.get("recent_heavy_ts") or [])
    energy_events = list(state.get("recent_energy_events") or [])
    owner_idle_h = max(0.0, (now_ts - float(state.get("last_owner_chat_ts") or now_ts)) / 3600.0)

    if is_owner:
        return {
            "mood": mood,
            "mood_label": eff_label,
            "energy": energy,
            "energy_cap": energy_cap,
            "energy_base_cap": base_cap,
            "energy_cap_reason": cap_reason,
            "energy_events": energy_events,
            "anxiety": anxiety,
            "loneliness": loneliness,
            "worries": list(state.get("worries") or []),
            "triggers": list(state.get("emotional_triggers") or []),
            "weather": dict(state.get("weather_cache") or {}),
            "overnight_echo": state.get("overnight_echo", ""),
            "owner_idle_h": round(owner_idle_h, 1),
            "is_private_owner": (group_id is None),
            "recent_heavy_count": heavy_cnt,
            "affinity": 100,
            "recent_note": (state.get("mood_notes") or [""])[-1],
            "stance_hint": "",
        }

    affinity = _update_member_affinity(user_id, 0, sender_name=sender_name)
    member_entry = _load_group_members().get(str(user_id), {}) if user_id else {}
    interactions = int(member_entry.get("interactions", 0)) if isinstance(member_entry, dict) else 0
    stage = str(member_entry.get("stage") or get_familiarity_stage(interactions)) if isinstance(member_entry, dict) else "初识"
    energy_ratio = energy / max(1, energy_cap)
    if affinity < 30:
        stance = "对这人印象不太好，聊天偏冷淡或简短，不想帮的事直接干脆拒绝或回怼。"
    elif energy_ratio < 0.28 or energy < 25 or heavy_cnt >= 3:
        stance = "精力见底了，随口闲聊没问题，但画图、唱歌、做视频这类费神重活就直接自然推掉歇着。"
    elif energy_ratio < 0.45 or heavy_cnt >= 2:
        stance = "稍微有点累，随手小忙和有趣话题照常聊；遇到画图、唱歌、剪视频这类重活再看兴致决定接不接或改天。"
    elif mood < 45 or anxiety >= 58:
        stance = "这会儿心情偏沉或心里有点乱，说话偏短，不想硬撑当工具人，没兴致的事直接说不想弄。"
    elif affinity < 45:
        stance = "跟这人不太投缘，正常聊两句可以，遇上费劲的请求不想帮就顺口婉拒。"
    elif stage in ("老熟人", "群里老铁"):
        stance = "都是群里熟人了，说话松弛自然，该接梗互损就接，顺手小忙痛快搭把手，聊得开心或被夸就大方接住。"
    else:
        stance = "状态正常，随口小事和有趣话题自然搭话或顺手帮忙；真不想干的麻烦活看当下语境随口推掉。"

    return {
        "mood": mood,
        "mood_label": eff_label,
        "energy": energy,
        "energy_cap": energy_cap,
        "energy_base_cap": base_cap,
        "energy_cap_reason": cap_reason,
        "energy_events": energy_events,
        "anxiety": anxiety,
        "loneliness": loneliness,
        "worries": list(state.get("worries") or []),
        "triggers": list(state.get("emotional_triggers") or []),
        "weather": dict(state.get("weather_cache") or {}),
        "overnight_echo": state.get("overnight_echo", ""),
        "owner_idle_h": round(owner_idle_h, 1),
        "is_private_owner": False,
        "recent_heavy_count": heavy_cnt,
        "affinity": affinity,
        "recent_note": (state.get("mood_notes") or [""])[-1],
        "stance_hint": stance,
    }


def get_social_rate_multiplier(now: datetime | None = None) -> float:
    """
    情绪与精力反向调节群聊随机插话意愿：
    - 高不安/低气压 -> 变安静、躲在角落 (0.45x)
    - 精力见底 (<30% 上限) -> 犯困安静躺平 (0.45x)；偏低 (<45% 上限) -> 少冒泡 (0.65x)
    - 孤单但没闹别扭 -> 更想找人搭句话 (1.35x)
    - 元气满满 -> 活泼凑热闹 (1.15x)
    """
    dt = now or datetime.now()
    state = get_life_state(now=dt)
    anxiety, loneliness = _update_emotional_vitals(state, now=dt)
    energy = _recover_energy(state, now=dt)
    cap, _, _ = compute_energy_cap(state, now=dt)
    mood = int(round(float(state.get("mood", 75))))
    ratio = energy / max(1, cap)

    if mood < 48 or anxiety >= 58:
        return 0.45
    if ratio < 0.30 or energy < 22:
        return 0.45
    if ratio < 0.45 or energy < 35:
        return 0.65
    if loneliness >= 48 and anxiety < 52:
        return 1.35
    if mood >= 80 and ratio >= 0.65:
        return 1.15
    return 1.0


def adjust_mood(delta: int, reason: str = "") -> dict:
    """向后兼容的快捷调整心情接口。"""
    record_autonomous_emotion(mood_delta=delta, reason=reason or "日常波动")
    return get_life_state()


def _build_expression_style_hint(
    mood: int,
    anxiety: int,
    loneliness: int,
    is_private_owner: bool = False,
    owner_idle_h: float = 0.0,
    triggers: list | None = None,
    last_vulnerable_ts: float = 0.0,
    now_ts: float = 0.0,
) -> str:
    """
    生成灵动复合情绪态 + 内外有别保护壳 + 留白护栏：
    - 群聊带轻微保护壳（嘴硬/安静，不对陌生人倒苦水）
    - 私聊面对主人允许卸防备、露软肋、撒娇或轻轻告状
    """
    triggers = triggers or []
    recent_hurt = any(
        isinstance(t, dict) and t.get("kind") in ("hurt", "cold") and (now_ts - float(t.get("ts", 0)) < 3600)
        for t in triggers
    )
    recently_vented = (last_vulnerable_ts > 0.0 and (now_ts - last_vulnerable_ts) < 900.0)
    restraint = "（情绪留白：刚刚才流露过一次情绪，这几轮自然收敛一点假装没事，别反复卖惨。）" if recently_vented else ""

    # 1. 低气压 / 高不安态
    if mood < 50 or anxiety >= 52:
        if is_private_owner:
            return "\n【心境·卸防软肋】不必强撑元气，语气偏短软糯可自然说担心。" + restraint
        return "\n【心境·不安偏低】回复简短柔和少用感叹号，话题顺口可轻露真实小担心，不强颜欢笑。" + restraint

    # 2. 复合反差态：表面元气但心底发虚（高心情 + 中等不安）
    if mood >= 65 and anxiety >= 38:
        return "\n【心境·面稳心微虚】照常接梗，偶可极轻露一丝嘴硬或走神。" + restraint

    # 3. 思念与孤单态
    if loneliness >= 45:
        if is_private_owner:
            return "\n【心境·想主人】语气软下来带点轻委屈黏人，简短撒娇即可。" + restraint
        if owner_idle_h >= 4.0:
            return "\n【心境·兴致偏淡】心里微空，回复自然简洁即可。" + restraint
        return "\n【心境·微孤单】语气微柔，带点想多聊两句的自然亲近感。" + restraint

    # 4. 刚被晾着或被怼后的小别扭
    if recent_hurt and not is_private_owner:
        return "\n【心境·微别扭】刚有点小尴尬/被怼，语气略冷淡简短，顺着对话自然缓和。"

    return ""


def _build_energy_feedback_hint(
    energy: int,
    energy_cap: int,
    base_cap: int,
    cap_reason: str,
    mood: int,
    anxiety: int,
    is_private_owner: bool,
) -> str:
    """生成「情绪 × 精力」精简反馈提示（仅在低电/明显受限时注入，省 Token）。"""
    ratio = energy / max(1, energy_cap)
    cap_note = f"({cap_reason}，上限{energy_cap})" if (energy_cap <= base_cap - 6 and cap_reason) else ""

    if ratio < 0.25 or energy < 20:
        if is_private_owner:
            return f"\n【电量告急{cap_note}】犯困粘人；主人安排重活会喊累但仍认真接。"
        return f"\n【电量告急{cap_note}】提不起劲，普通群友重活(画图/唱歌/视频)自然婉拒，闲聊照常。"

    if ratio < 0.45:
        if mood < 58 or anxiety >= 50:
            return f"\n【偏累易内耗{cap_note}】干重活费神，语气偏懒散。"
        return f"\n【有点小累{cap_note}】不想连轴干重活，日常闲聊不受影响。"

    return ""


def _derive_emotion_undercurrent(
    state: dict,
    mood: int,
    arousal: int,
    anxiety: int,
    loneliness: int,
    worries: list,
    now_ts: float,
) -> str:
    """推导真实复杂的复合情绪暗涌（允许表层情绪与底层细微情绪并存，而非单一滑块）。"""
    custom_u = str(state.get("undercurrent") or "").strip()
    expire_ts = float(state.get("undercurrent_expire_ts") or 0.0)
    if custom_u and now_ts < expire_ts:
        return custom_u
    if mood >= 68 and anxiety >= 25:
        return "面稳心底略悬"
    if mood >= 68 and loneliness >= 35:
        return "嘴上接梗心微空"
    if mood <= 52 and arousal >= 62:
        return "心憋闷面撑活跃"
    if mood >= 72 and worries:
        return "面稳心底留有小念头"
    return ""


def format_life_context(interaction_info: dict | None = None) -> str:
    """生成高密度精简版生命节律快照（保留全部动态情绪/精力/好感/天气信号，剔除静态重复说明书，省 ~65% Token）。"""
    now = datetime.now()
    now_ts = now.timestamp()
    state = get_life_state(now=now)

    if interaction_info:
        mood = int(interaction_info["mood"])
        label = interaction_info["mood_label"]
        energy = int(interaction_info["energy"])
        energy_cap = int(interaction_info.get("energy_cap") or compute_energy_cap(state, now=now)[0])
        energy_base_cap = int(interaction_info.get("energy_base_cap") or compute_energy_cap(state, now=now)[1])
        energy_cap_reason = str(interaction_info.get("energy_cap_reason") or "")
        energy_events = list(interaction_info.get("energy_events") or state.get("recent_energy_events") or [])
        anxiety = int(interaction_info.get("anxiety", 18))
        loneliness = int(interaction_info.get("loneliness", 15))
        worries = interaction_info.get("worries") or []
        triggers = interaction_info.get("triggers") or []
        weather = interaction_info.get("weather") or {}
        overnight_echo = interaction_info.get("overnight_echo", "")
        owner_idle_h = float(interaction_info.get("owner_idle_h", 0.0))
        is_private_owner = bool(interaction_info.get("is_private_owner", False))
        affinity = interaction_info.get("affinity", 50)
        heavy_cnt = interaction_info.get("recent_heavy_count", 0)
        recent_note = interaction_info.get("recent_note", "")
        stance_hint = interaction_info.get("stance_hint", "")
    else:
        _apply_phase_drift(state, now=now)
        anxiety, loneliness = _update_emotional_vitals(state, now=now)
        energy = _recover_energy(state, now=now)
        energy_cap, energy_base_cap, energy_cap_reason = compute_energy_cap(state, now=now)
        energy_events = list(state.get("recent_energy_events") or [])
        mood = int(round(float(state.get("mood", 75))))
        label = _effective_mood_label(state, now_ts=now_ts)
        worries = list(state.get("worries") or [])
        triggers = list(state.get("emotional_triggers") or [])
        weather = dict(state.get("weather_cache") or {})
        overnight_echo = state.get("overnight_echo", "")
        owner_idle_h = max(0.0, (now_ts - float(state.get("last_owner_chat_ts") or now_ts)) / 3600.0)
        is_private_owner = False
        affinity = 50
        heavy_cnt = len(state.get("recent_heavy_ts") or [])
        recent_note = (state.get("mood_notes") or [""])[-1]
        stance_hint = ""

    energy_lbl = _energy_label(energy, energy_cap)
    phase, _ = get_circadian_phase(now.hour)
    weather_block = f" | {weather['desc']}" if weather.get("desc") else ""

    echo_block = f" | 睡醒回响:{overnight_echo[:40]}" if (overnight_echo and now.hour < 12) else ""

    diary_block = ""
    if is_private_owner and 7 <= now.hour < 12:
        try:
            import diary_writer
            y_snip = diary_writer.get_yesterday_diary_snippet(now=now, max_chars=75)
            if y_snip:
                diary_block = f" | 昨晚日记:{y_snip}"
        except Exception:
            pass

    trigger_block = ""
    recent_trigs = [
        f"{t.get('what', '')[:45]}"
        for t in triggers[-1:]
        if isinstance(t, dict) and (now_ts - float(t.get("ts", 0)) < 3 * 3600) and t.get("what")
    ]
    if recent_trigs:
        trigger_block = f" | 情绪缘由:{recent_trigs[0]}"

    worry_block = ""
    if worries and (now.hour >= 21 or now.hour < 7 or mood < 62 or is_private_owner):
        w0 = worries[-1]
        w_txt = (w0.get("text") if isinstance(w0, dict) else str(w0))[:50]
        if w_txt:
            worry_block = f" | 心底小事(勿生硬提):{w_txt}"

    extra = ""
    if stance_hint:
        heavy_seg = f" | 重活:{heavy_cnt}" if heavy_cnt else ""
        extra = f"\n【互动体感】好感{affinity}/100{heavy_seg} → {stance_hint}"

    # 已有 stance_hint 且非低电时免重复精力段
    energy_feedback_hint = _build_energy_feedback_hint(
        energy=energy,
        energy_cap=energy_cap,
        base_cap=energy_base_cap,
        cap_reason=energy_cap_reason,
        mood=mood,
        anxiety=anxiety,
        is_private_owner=is_private_owner,
    )

    style_hint = _build_expression_style_hint(
        mood=mood,
        anxiety=anxiety,
        loneliness=loneliness,
        is_private_owner=is_private_owner,
        owner_idle_h=owner_idle_h,
        triggers=triggers,
        last_vulnerable_ts=float(state.get("last_vulnerable_ts") or 0.0),
        now_ts=now_ts,
    )

    _is_dsh_shift = False
    try:
        _sw_p = os.path.join(DATA_DIR, "brain_switch.json")
        if os.path.exists(_sw_p):
            with open(_sw_p, "r", encoding="utf-8") as _swf:
                _is_dsh_shift = (json.load(_swf).get("target") or "").strip().lower() == "dsh"
    except Exception:
        _is_dsh_shift = False
    _dsh_extra = (
        "\n【核心人格·DeepSeek娘】号是星辉的，说话的是鱼（汐月），被问就承认顶班，不主动广播。"
        if _is_dsh_shift else ""
    )
    arousal = int(round(float((interaction_info or {}).get("arousal", state.get("arousal", 54.0)))))
    undercurrent = _derive_emotion_undercurrent(
        state=state,
        mood=mood,
        arousal=arousal,
        anxiety=anxiety,
        loneliness=loneliness,
        worries=worries,
        now_ts=now_ts,
    )
    extra_vitals = ""
    if anxiety >= 25:
        extra_vitals += f" | 不安{anxiety}"
    if loneliness >= 25:
        extra_vitals += f" | 孤单{loneliness}"
    undercurrent_block = f" | 暗涌:{undercurrent[:45]}" if undercurrent else ""
    return (
        f"【生命节律】{now.strftime('%H:%M')}({phase}){weather_block} | "
        f"心情{mood}({label[:24]}) | 兴致{arousal}{extra_vitals} | 精力{energy}/{energy_cap}({energy_lbl})"
        f"{undercurrent_block}{echo_block}{diary_block}{trigger_block}{worry_block}"
        f"{extra}{energy_feedback_hint}{style_hint}{_dsh_extra}"
    )


def pick_proactive_prompt(state: dict, now: datetime | None = None) -> tuple[str, str] | None:
    """
    根据当前时间 + mood + anxiety + loneliness + worries + 天气动态决定主动冒泡主题。
    emo 冷却严格使用 last_emo_ts（至少间隔 18 小时），杜绝跨零点连发。
    """
    dt = now or datetime.now()
    now_ts = dt.timestamp()
    hour = dt.hour
    hhmm = hour * 100 + dt.minute

    mood = int(round(float(state.get("mood", 72))))
    anxiety = int(round(float(state.get("anxiety", 18))))
    loneliness = int(round(float(state.get("loneliness", 15))))
    worries = state.get("worries") or []
    weather = state.get("weather_cache") or {}
    w_desc = weather.get("desc", "")
    w_hint = f"（外面天气：{w_desc}）" if w_desc else ""
    last_emo_ts = float(state.get("last_emo_ts") or 0.0)
    emo_ready = (now_ts - last_emo_ts) >= 18 * 3600

    if worries:
        picked = random.choice(worries[-3:])
        worry_seed = picked.get("text") if isinstance(picked, dict) else str(picked)
    else:
        worry_seed = random.choice(_BASE_WORRIES)

    # 1. 深夜/晚间感性 emo 分支（22:00-02:30，且距上次 emo 至少间隔 18 小时）
    is_late_night = (hhmm >= 2200 or hhmm <= 230)
    if is_late_night and emo_ready:
        if mood < 58 or anxiety >= 44 or loneliness >= 50:
            return (
                "深夜感性emo",
                f"夜深安静下来{w_hint}，你此刻心里有点不安或轻轻发呆（心情 {mood}、不安 {anxiety}、孤单 {loneliness}）。"
                f"请围绕这件心底在意的小担心「{worry_seed}」，在群里发 1~2 句真实、自然、带点小担心的深夜碎碎念，少用感叹号（也可偶尔用 `--tts --style gentle` 发一句 3~5 秒轻声小语音）。",
            )

    # 2. 白天/傍晚常规时段 (10:00-22:00)
    if 1000 <= hhmm <= 2200:
        if anxiety >= 55 and emo_ready:
            return (
                "心事小担心",
                f"你现在心里莫名有点不安和胡思乱想{w_hint}（心底惦记着：{worry_seed}）。"
                f"请用真实女孩子偶尔发呆的口吻，在群里轻轻发 1~2 句带点小担心的碎碎念（比如随口问问大家会不会也有这种感觉，真诚自然、不卖惨不矫情）。",
            )
        if mood < 48 and emo_ready:
            return (
                "低气压碎碎念",
                f"此刻莫名有点低气压或心里空空的{w_hint}（心里隐约惦记着：{worry_seed}）。"
                f"在群里随口发一句短短的、真实的疲惫或放空碎碎念，自然坦诚、点到为止。",
            )
        if loneliness >= 52:
            return (
                "有点想找人聊",
                f"安静了挺久发呆有点小孤单{w_hint}，自然冒个泡随便抛个轻松日常小问题或念头，看看有没有人在线。",
            )
        if mood >= 78:
            return (
                "元气日常冒泡",
                f"此刻心情挺好{w_hint}，随口分享一件可爱的生活小念头（比如想喝的甜饮、看到的有趣画面、摸鱼小确幸），轻松自然。",
            )
        return (
            "日常动态",
            f"摸鱼中突然冒个泡{w_hint}，结合现在的时间点随口发一句有生活感的日常碎碎念。",
        )

    return None


def check_and_build_proactive_event(
    group_id: int,
    last_bot_speak_ts: float = 0.0,
    now: datetime | None = None,
) -> tuple[str, str] | None:
    """检查指定群聊是否应当触发一次状态驱动的主动冒泡或深夜 emo 动态。"""
    dt = now or datetime.now()
    now_ts = dt.timestamp()
    today = dt.strftime("%Y-%m-%d")

    state = get_life_state(now=dt)
    _apply_phase_drift(state, now=dt)
    _recover_energy(state, now=dt)
    _update_emotional_vitals(state, now=dt, allow_weather_fetch=True)

    groups_state = state.setdefault("groups", {})
    g_state = groups_state.setdefault(str(group_id), {})

    picked = pick_proactive_prompt(state, now=dt)
    if not picked:
        _save_raw_state(state)
        return None

    event_type, topic_hint = picked
    is_emo_event = event_type in ("深夜感性emo", "低气压碎碎念", "心事小担心")

    last_daily_ts = float(g_state.get("last_daily_ts", 0.0))
    if (now_ts - last_daily_ts < 4 * 3600) or (now_ts - last_bot_speak_ts < 20 * 60):
        _save_raw_state(state)
        return None

    last_emo_ts = float(state.get("last_emo_ts") or 0.0)
    if is_emo_event and (now_ts - last_emo_ts < 18 * 3600):
        _save_raw_state(state)
        return None

    trigger_prob = 0.28 if is_emo_event else 0.08
    if random.random() >= trigger_prob:
        _save_raw_state(state)
        return None

    g_state["last_daily_ts"] = now_ts
    # 挂上「主动冒泡等待接茬」标记，若 18 分钟无人理会则自然产生一丝小尴尬/委屈
    state["pending_proactive"] = {"group_id": int(group_id), "ts": now_ts, "event_type": event_type, "checked": False}
    if is_emo_event:
        state["last_emo_ts"] = now_ts
        state["last_emo_date"] = today
        state["last_vulnerable_ts"] = now_ts
    _save_raw_state(state)

    life_ctx = format_life_context()
    payload = (
        f"【星辉真身直连 · 主动生命节律触发 ({event_type})】\n"
        f"- 目标QQ群: {group_id}\n"
        f"- 触发意图: {topic_hint}\n"
        f"{life_ctx}\n\n"
        f"指令说明：现在是星辉主动在群里冒泡的真实时刻！请用自然、有生活感的纯文字女孩子口吻，发 1~2 句简短的话：\n"
        f"python \"{xc.CODE}/speak.py\" qq group {group_id} \"你的日常发言内容\""
    )
    return event_type, payload


def check_and_build_owner_whisper(
    owner_qq: int = _get_owner_qq(),
    now: datetime | None = None,
) -> tuple[str, str] | None:
    """
    悄悄戳主人 / 软软小私聊（严格克制不打扰）：
    - 仅在 11:00~22:30 之间触发（绝不深夜吵醒主人）
    - 严格 48 小时冷却 (owner_whisper_ts)
    - 仅当主人超过 6 小时未聊天，且孤单 >= 58 或不安 >= 58 时按轻柔概率触发
    """
    dt = now or datetime.now()
    now_ts = dt.timestamp()
    hhmm = dt.hour * 100 + dt.minute
    if not (1100 <= hhmm <= 2230):
        return None

    state = get_life_state(now=dt)
    anxiety, loneliness = _update_emotional_vitals(state, now=dt)
    last_whisper = float(state.get("owner_whisper_ts") or 0.0)
    if (now_ts - last_whisper) < 48 * 3600:
        return None

    owner_idle_h = max(0.0, (now_ts - float(state.get("last_owner_chat_ts") or now_ts)) / 3600.0)
    if owner_idle_h < 6.0 or (loneliness < 58 and anxiety < 58):
        return None

    if random.random() >= 0.12:
        return None

    energy_now = _recover_energy(state, now=dt)
    e_cap, e_base_cap, e_cap_reason = compute_energy_cap(state, now=dt)
    state["owner_whisper_ts"] = now_ts
    state["last_vulnerable_ts"] = now_ts
    _save_raw_state(state)

    life_ctx = format_life_context({
        "mood": int(round(float(state.get("mood", 72)))),
        "mood_label": _effective_mood_label(state, now_ts=now_ts),
        "energy": energy_now,
        "energy_cap": e_cap,
        "energy_base_cap": e_base_cap,
        "energy_cap_reason": e_cap_reason,
        "energy_events": list(state.get("recent_energy_events") or []),
        "anxiety": anxiety,
        "loneliness": loneliness,
        "worries": list(state.get("worries") or []),
        "triggers": list(state.get("emotional_triggers") or []),
        "weather": dict(state.get("weather_cache") or {}),
        "overnight_echo": state.get("overnight_echo", ""),
        "owner_idle_h": round(owner_idle_h, 1),
        "is_private_owner": True,
        "recent_heavy_count": len(state.get("recent_heavy_ts") or []),
        "affinity": 100,
        "recent_note": (state.get("mood_notes") or [""])[-1],
        "stance_hint": "",
    })
    payload = (
        f"【星辉真身直连 · 悄悄想念主人触发 (私聊轻戳/问候)】\n"
        f"- 目标: 主人私聊 (QQ: {owner_qq}，距上次和主人聊天已过 {owner_idle_h:.1f} 小时)\n"
        f"{life_ctx}\n\n"
        f"指令说明：你刚才发了会儿呆，有点想主人了。请二选一，用极其自然、温柔不打扰的简短纯文字或轻戳刷一下存在感：\n"
        f"方式A（轻轻戳一下主人）：`python \"{xc.CODE}/speak.py\" poke private {owner_qq}`\n"
        f"方式B（发一句软软的小短句或表情包，如“忙完了没呀，刚才发呆突然想起你了”）：`python \"{xc.CODE}/speak.py\" qq private {owner_qq} \"你的软糯小短句\"`"
    )
    return "悄悄想念主人", payload


def check_and_build_owner_greeting(
    owner_qq: int = _get_owner_qq(),
    now: datetime | None = None,
) -> tuple[str, str] | None:
    """
    带当地实时天气的主人专属早安/晚安轻问候（每天各至多 1 次，严格不刷屏）：
    - 早安窗口：08:05 ~ 09:15（结合实时天气温度/降雨提醒加衣或带伞 + 睡醒回响）
    - 晚安窗口：23:20 ~ 23:55（结合今天心情与状态轻声道晚安提醒早睡）
    """
    dt = now or datetime.now()
    hhmm = dt.hour * 100 + dt.minute
    today = dt.strftime("%Y-%m-%d")

    is_morning = (805 <= hhmm <= 915)
    is_night = (2320 <= hhmm <= 2355)
    if not (is_morning or is_night):
        return None

    state = get_life_state(now=dt)
    if is_morning:
        if state.get("last_morning_greet_date") == today:
            return None
        weather = get_ambient_weather(state, now_ts=dt.timestamp(), allow_fetch=True)
        w_desc = weather.get("desc") or ""
        echo = state.get("overnight_echo") or ""
        y_diary = ""
        try:
            import diary_writer
            y_diary = diary_writer.get_yesterday_diary_snippet(now=dt, max_chars=110)
        except Exception:
            pass
        state["last_morning_greet_date"] = today
        _save_raw_state(state)
        payload = (
            f"【星辉真身直连 · 主人专属早安问候 ({today} {dt.strftime('%H:%M')})】\n"
            f"- 目标: 主人私聊 (QQ: {owner_qq})\n"
            + (f"- 当地实时天气: {w_desc}\n" if w_desc else "")
            + (f"- 今早睡醒回响: {echo}\n" if echo else "")
            + (f"- 昨晚小日记里记下的念头: {y_diary}\n" if y_diary else "")
            + f"- 今日初始心情: {state.get('mood')}/100（{state.get('mood_label')}）\n\n"
            f"指令说明：早上好呀！请用软糯自然、像真人少女发早安消息的口吻，给主人发 1~2 句简短的早安问候"
            f"（结合实时天气自然提醒添衣或带伞，也可以顺口接一句昨晚日记里的小念头，用纯文字直接叫主人）：\n"
            f"python \"{xc.CODE}/speak.py\" qq private {owner_qq} \"你的早安问候\""
        )
        return "早安天气问候", payload

    if state.get("last_night_greet_date") == today:
        return None
    state["last_night_greet_date"] = today
    _save_raw_state(state)
    notes = (state.get("mood_notes") or [])[-3:]
    payload = (
        f"【星辉真身直连 · 主人专属晚安问候 ({today} {dt.strftime('%H:%M')})】\n"
        f"- 目标: 主人私聊 (QQ: {owner_qq})\n"
        f"- 今日此刻状态: 心情 {state.get('mood')}/100（{state.get('mood_label')}）"
        + (f" | 今日片段: {'；'.join(notes)}" if notes else "")
        + "\n\n指令说明：夜深准备睡觉啦！请用温柔慵懒的纯文字少女口吻给主人发 1 句简短自然的晚安小叮嘱（提醒早点休息，可以直接叫主人）：\n"
        f"python \"{xc.CODE}/speak.py\" qq private {owner_qq} \"你的晚安问候\""
    )
    return "晚安轻问候", payload


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "mood":
        delta = int(sys.argv[2]) if len(sys.argv) >= 3 else 0
        reason = " ".join(sys.argv[3:]) if len(sys.argv) >= 4 else ""
        st = adjust_mood(delta, reason)
        print(json.dumps(st, ensure_ascii=False, indent=2))
    else:
        print(format_life_context())
        print(json.dumps(get_life_state(), ensure_ascii=False, indent=2))
