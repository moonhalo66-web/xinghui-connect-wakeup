"""本机选配的天气服务。可用实况站和 Open-Meteo 预报，按配置隔离缓存。"""
from __future__ import annotations

import xh_config as xc

import datetime
import json
import os
import time
import urllib.request

BASE_DIR = str(xc.ROOT)
CACHE_FILE = os.path.join(BASE_DIR, "data", "weather_cache.json")

CACHE_TTL_SEC = 1200  # 20 分钟缓存

_WMO_ZH: dict[int, str] = {
    0: "晴",
    1: "大部晴朗",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "冻雾",
    51: "毛毛雨",
    53: "小雨",
    55: "细雨",
    56: "冻毛毛雨",
    57: "冻雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "阵雨",
    81: "中阵雨",
    82: "强阵雨",
    85: "阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷阵雨伴冰雹",
}

_WEEKDAY_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _http_get_text(url: str, headers: dict[str, str], timeout: float = 5.0) -> str:
    openers = [
        urllib.request.build_opener(urllib.request.ProxyHandler({})),
        urllib.request.build_opener(),
    ]
    last_err: Exception | None = None
    for opener in openers:
        try:
            req = urllib.request.Request(url, headers=headers)
            with opener.open(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as exc:
            last_err = exc
            continue
    if last_err:
        raise last_err
    return ""


def _fetch_cma_live(station) -> dict:
    url = f"http://d1.weather.com.cn/sk_2d/{station}.html"
    raw = _http_get_text(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "http://www.weather.com.cn/",
        },
        timeout=4.5,
    )
    if "=" not in raw:
        return {}
    payload = json.loads(raw.split("=", 1)[1].strip().rstrip(";"))
    if not isinstance(payload, dict):
        return {}

    def _to_float(val: object) -> float | None:
        try:
            s = str(val).strip()
            if not s or s == "暂无实况":
                return None
            return float(s)
        except Exception:
            return None

    return {
        "source": "CMA",
        "city": str(payload.get("cityname") or "本地").strip(),
        "weather": str(payload.get("weather") or "").strip(),
        "temp": _to_float(payload.get("temp")),
        "wind_dir": str(payload.get("WD") or "").strip(),
        "wind_scale": str(payload.get("WS") or "").strip(),
        "humidity": str(payload.get("SD") or "").strip(),
        "aqi": _to_float(payload.get("aqi")),
        "visibility": str(payload.get("njd") or "").strip(),
        "obs_time": str(payload.get("time") or "").strip(),
    }


def _fetch_open_meteo(lat, lon) -> dict:
    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        f"&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
        f"&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum"
        f"&timezone=Asia%2FShanghai&forecast_days=3"
    )
    raw = _http_get_text(url, headers={"User-Agent": "XingHuiWeather/1.0"}, timeout=6.5)
    data = json.loads(raw)
    if not isinstance(data, dict):
        return {}

    cur = data.get("current") or {}
    daily = data.get("daily") or {}
    days: list[dict] = []
    dates = daily.get("time") or []
    codes = daily.get("weather_code") or []
    tmaxs = daily.get("temperature_2m_max") or []
    tmins = daily.get("temperature_2m_min") or []
    pops = daily.get("precipitation_probability_max") or []
    precs = daily.get("precipitation_sum") or []

    for i, d_str in enumerate(dates):
        code = int(codes[i]) if i < len(codes) and codes[i] is not None else 2
        days.append({
            "date": str(d_str),
            "weather": _WMO_ZH.get(code, "多云"),
            "temp_max": tmaxs[i] if i < len(tmaxs) else None,
            "temp_min": tmins[i] if i < len(tmins) else None,
            "pop": pops[i] if i < len(pops) else None,
            "precip_mm": precs[i] if i < len(precs) else None,
        })

    cur_code = int(cur.get("weather_code", 2)) if cur.get("weather_code") is not None else 2
    return {
        "source": "Open-Meteo",
        "temp": cur.get("temperature_2m"),
        "apparent_temp": cur.get("apparent_temperature"),
        "humidity": f"{round(float(cur['relative_humidity_2m']))}%" if cur.get("relative_humidity_2m") is not None else "",
        "weather": _WMO_ZH.get(cur_code, "多云"),
        "wind_kmh": cur.get("wind_speed_10m"),
        "days": days,
    }


def _load_cache() -> dict:
    try:
        if os.path.exists(CACHE_FILE):
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict):
                    return d
    except Exception:
        pass
    return {}


def _save_cache(data: dict) -> None:
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        tmp = CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


def get_local_weather(force_refresh: bool = False) -> dict:
    station, coords, key = xc.weather_location()
    if not key:
        raise ValueError("未配置天气站或坐标，已跳过天气查询")
    now_ts = time.time()
    cached = _load_cache()
    if cached.get("location") != key:
        cached = {}
    if (
        not force_refresh
        and cached
        and (now_ts - float(cached.get("ts") or 0.0) < CACHE_TTL_SEC)
        and (cached.get("cma") or cached.get("om"))
    ):
        return cached

    cma: dict = {}
    om: dict = {}
    try:
        cma = _fetch_cma_live(station) if station else {}
    except Exception:
        cma = {}
    try:
        om = _fetch_open_meteo(*coords) if coords else {}
    except Exception:
        om = {}

    if not cma and not om:
        if cached:
            return cached
        raise RuntimeError("天气源暂时均不可达")

    bundle = {
        "location": key,
        "ts": round(now_ts, 1),
        "updated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "cma": cma,
        "om": om,
    }
    _save_cache(bundle)
    return bundle


def _aqi_level(aqi: float | None) -> str:
    if aqi is None:
        return ""
    v = float(aqi)
    if v <= 50:
        return "优"
    if v <= 100:
        return "良"
    if v <= 150:
        return "轻度污染"
    if v <= 200:
        return "中度污染"
    return "重度污染"


def _build_tips(weather_text: str, temp_now: float | None, tmin: float | None, tmax: float | None, pop: float | None, aqi: float | None) -> str:
    tips: list[str] = []
    if ("雨" in weather_text) or (pop is not None and float(pop) >= 45):
        tips.append("出门记得揣把伞，别淋成落汤鸡")
    if aqi is not None and float(aqi) > 100:
        tips.append("空气带点霾，敏感的出门可以戴个口罩")
    elif "雾" in weather_text or "霾" in weather_text:
        tips.append("外面能见度一般，骑车走路慢点")

    ref_t = tmin if tmin is not None else temp_now
    if ref_t is not None and float(ref_t) <= 8:
        tips.append("早晚挺冻人的，厚外套/羽绒服别脱太早")
    elif ref_t is not None and float(ref_t) <= 14:
        tips.append("早晚微凉，套件卫衣或外套稳妥")
    elif tmax is not None and float(tmax) >= 30:
        tips.append("太阳毒得很，多喝水注意防晒")

    if tmin is not None and tmax is not None and (float(tmax) - float(tmin)) >= 10:
        tips.append("今天温差大，洋葱穿衣法最舒服")

    if not tips:
        tips.append("天气还挺舒服，适合出门遛弯干饭")
    return "；".join(tips[:2]) + "~"


def _fmt_temp(v: float | None) -> str:
    if v is None:
        return "--"
    f = float(v)
    return f"{f:.0f}°C" if abs(f - round(f)) < 0.05 else f"{f:.1f}°C"


def _day_label(date_str: str, idx: int) -> str:
    prefix = ("今天", "明天", "后天")[idx] if idx < 3 else date_str[5:]
    try:
        dt = datetime.datetime.strptime(date_str, "%Y-%m-%d")
        return f"{prefix}({ _WEEKDAY_ZH[dt.weekday()] })"
    except Exception:
        return prefix


def format_group_morning_weather(now: datetime.datetime | None = None, force_refresh: bool = False) -> str:
    """订阅群每日清晨自动天气播报（公开群口吻，严禁出现“主人”）。"""
    dt = now or datetime.datetime.now()
    wd = _WEEKDAY_ZH[dt.weekday()]
    data = get_local_weather(force_refresh=force_refresh)
    cma = data.get("cma") or {}
    om = data.get("om") or {}
    days = om.get("days") or []

    w_now = cma.get("weather") or om.get("weather") or "多云"
    t_now = cma.get("temp") if cma.get("temp") is not None else om.get("temp")
    apparent = om.get("apparent_temp")
    humidity = cma.get("humidity") or om.get("humidity") or ""
    wind_txt = f"{cma.get('wind_dir', '')}{cma.get('wind_scale', '')}".strip()
    aqi = cma.get("aqi")

    today_d = days[0] if len(days) > 0 else {}
    tmin = today_d.get("temp_min")
    tmax = today_d.get("temp_max")
    pop = today_d.get("pop")

    lines = [f"早安！今天 {dt.strftime('%m月%d日')} {wd}，本地天气预报来咯："]

    live_parts = [f"{w_now} {_fmt_temp(t_now)}"]
    if apparent is not None:
        live_parts.append(f"体感 {_fmt_temp(apparent)}")
    if humidity:
        live_parts.append(f"湿度 {humidity}")
    if wind_txt:
        live_parts.append(wind_txt)
    if aqi is not None:
        live_parts.append(f"空气 {_aqi_level(aqi)}(AQI {int(round(aqi))})")
    lines.append("· 实况：" + " | ".join(live_parts))

    if tmin is not None or tmax is not None:
        today_w = today_d.get("weather") or w_now
        pop_str = f"，降水概率 {int(round(float(pop)))}%" if pop is not None else ""
        lines.append(f"· 今日：{today_w}，{_fmt_temp(tmin)} ~ {_fmt_temp(tmax)}{pop_str}")

    if len(days) > 1:
        fut = []
        for idx in (1, 2):
            if idx < len(days):
                d = days[idx]
                p = f"({int(round(float(d['pop'])))}%雨)" if d.get("pop") is not None and float(d["pop"]) >= 30 else ""
                fut.append(f"{_day_label(d['date'], idx)} {d['weather']} {_fmt_temp(d['temp_min'])}~{_fmt_temp(d['temp_max'])}{p}")
        if fut:
            lines.append("· 后续：" + " / ".join(fut))

    lines.append("· 提醒：" + _build_tips(w_now, t_now, tmin, tmax, pop, aqi))
    return "\n".join(lines)


def format_group_instant_weather(query_text: str = "") -> str:
    """订阅群 0-Token 秒查天气版（精简清爽，支持问今天/明天/下雨吗）。"""
    data = get_local_weather(force_refresh=False)
    cma = data.get("cma") or {}
    om = data.get("om") or {}
    days = om.get("days") or []

    w_now = cma.get("weather") or om.get("weather") or "多云"
    t_now = cma.get("temp") if cma.get("temp") is not None else om.get("temp")
    apparent = om.get("apparent_temp")
    humidity = cma.get("humidity") or om.get("humidity") or ""
    aqi = cma.get("aqi")
    obs_t = cma.get("obs_time") or ""

    today_d = days[0] if len(days) > 0 else {}
    tmin = today_d.get("temp_min")
    tmax = today_d.get("temp_max")
    pop = today_d.get("pop")

    q = (query_text or "").strip()
    if "明天" in q and len(days) < 2:
        return "没有获取到明天的预报。"
    if "明天" in q and len(days) > 1:
        tmr = days[1]
        pop_s = f"，降水概率 {int(round(float(tmr['pop'])))}%" if tmr.get("pop") is not None else ""
        return (
            f"本地 明天（{tmr['date'][5:]}）预报：{tmr['weather']}，"
            f"{_fmt_temp(tmr['temp_min'])} ~ {_fmt_temp(tmr['temp_max'])}{pop_s}。"
            f"\n" + _build_tips(str(tmr.get("weather") or ""), None, tmr.get("temp_min"), tmr.get("temp_max"), tmr.get("pop"), None)
        )

    header = f"本地天气" + (f"（{obs_t}实况）" if obs_t else "") + "："
    live_parts = [f"{w_now} {_fmt_temp(t_now)}"]
    if apparent is not None:
        live_parts.append(f"体感 {_fmt_temp(apparent)}")
    if humidity:
        live_parts.append(f"湿度 {humidity}")
    if aqi is not None:
        live_parts.append(f"AQI {int(round(aqi))}({_aqi_level(aqi)})")

    lines = [header + " | ".join(live_parts)]
    if tmin is not None or tmax is not None:
        pop_s = f"，降水概率 {int(round(float(pop)))}%" if pop is not None else ""
        lines.append(f"今天：{today_d.get('weather') or w_now} {_fmt_temp(tmin)}~{_fmt_temp(tmax)}{pop_s}")
    if len(days) > 1:
        tmr = days[1]
        lines.append(f"明天：{tmr['weather']} {_fmt_temp(tmr['temp_min'])}~{_fmt_temp(tmr['temp_max'])}")
    lines.append("贴士：" + _build_tips(w_now, t_now, tmin, tmax, pop, aqi))
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    if "--instant" in sys.argv:
        print(format_group_instant_weather(" ".join(sys.argv[2:])))
    else:
        print(format_group_morning_weather(force_refresh="--fresh" in sys.argv))
