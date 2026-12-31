# -*- coding: utf-8 -*-
r"""
星辉 0-Token 条件反射缓存引擎 (Heuristic Learning Reflex Cache)
=================================================================
核心理念：「条件反射是智能的缓存」——将主人高频、确定性、无歧义的查询与控制指令
沉淀为纯本地确定性代码，在网关层毫秒级直出结果，0 Token 消耗、不唤醒云端大模型。

设计铁律：
- 仅在【主人一对一私聊】且【纯短口令精准匹配】时触发，绝不误拦截正常聊天或复杂诉求；
- 所有处理器均自带超时与异常兜底，失败则返回 None 自动回退给星辉主控大脑。
"""
from __future__ import annotations

import xh_config as xc

import datetime
import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

BASE_DIR = str(xc.ROOT)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
WEATHER_GROUP_ID = int(xc.config().get("weather_group_id") or 0)
_GROUP_WEATHER_COOLDOWN_SEC = 30.0
_last_group_weather_ts: dict[int, float] = {}
BRAIN_CFG = os.path.join(BASE_DIR, "active_brain.json")
ARCHIVE_DB = os.path.join(BASE_DIR, "data", "chat_archive.db")
EVOLVE_REPORT = os.path.join(BASE_DIR, "data", "daily_evolve_report.md")
REGRESSION_SCRIPT = os.path.join(BASE_DIR, "scripts", "regression_check.py")
EVOLVE_SCRIPT = os.path.join(BASE_DIR, "scripts", "night_self_evolve.py")
BRAIN_ROOT = os.path.expanduser("~/.gemini/antigravity/brain")

NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run_ps(ps_cmd: str, timeout: float = 6.0) -> str:
    cp = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=NO_WIN,
    )
    return (cp.stdout or "").strip()


def _handle_battery() -> str:
    out = _run_ps(
        "$b = Get-CimInstance -Namespace root\\wmi -ClassName BatteryStatus | Select-Object -First 1; "
        "$p = (Get-CimInstance Win32_Battery | Select-Object -First 1).EstimatedChargeRemaining; "
        "Write-Output \"$p|$($b.PowerOnline)|$($b.Charging)|$($b.Discharging)|$($b.ChargeRate)|$($b.DischargeRate)\""
    )
    parts = out.split("|")
    if len(parts) < 6:
        raise RuntimeError(f"battery parse failed: {out}")
    pct, online, chg, dis, cr, dr = parts[:6]
    mode = "外接直供锁电中" if (online == "True" and chg == "False" and dis == "False") else (
        "充电中" if chg == "True" else ("电池供电放电中" if dis == "True" else "待机")
    )
    return (
        f"[0-Token 条件反射秒查] 主人，电脑当前电量 {pct}%（{mode}），"
        f"外接电源={online} / 充电电流={cr} / 放电电流={dr}，电池稳稳的~"
    )


def _handle_status() -> str:
    out = _run_ps(
        "$ps = Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%'\" | "
        "Where-Object { $_.CommandLine -match 'xinghui_qq_bot|xinghui_guardian|reminder_daemon' } | "
        "ForEach-Object { $m = [regex]::Match($_.CommandLine, '([a-zA-Z0-9_]+\\.py)'); "
        "if ($m.Success) { $m.Groups[1].Value + '(' + $_.ProcessId + ')' } }; "
        "$ps -join ', '"
    )
    paused = []
    try:
        with open(BRAIN_CFG, "r", encoding="utf-8") as f:
            paused = json.load(f).get("paused_groups") or []
    except Exception:
        pass
    p_str = ", ".join(str(x) for x in paused) if paused else "无（全群在线）"
    return (
        f"[0-Token 条件反射秒查] 后台常驻进程：{out or '未检测到'}\n"
        f"当前暂停群：{p_str}"
    )


def _handle_today_stats() -> str:
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    msg_tot = 0
    priv_cnt = 0
    grp_cnt = 0
    if os.path.exists(ARCHIVE_DB):
        conn = sqlite3.connect(f"file:{ARCHIVE_DB}?mode=ro", uri=True, timeout=1.0)
        for route, cnt in conn.execute(
            "SELECT route_key, COUNT(*) FROM messages WHERE date_str LIKE ? AND role='assistant' GROUP BY route_key",
            (today + "%",),
        ):
            msg_tot += cnt
            if str(route).startswith("private_"):
                priv_cnt += cnt
            elif str(route).startswith("group_"):
                grp_cnt += cnt
        conn.close()

    tz_bj = datetime.timezone(datetime.timedelta(hours=8))
    now_bj = datetime.datetime.now(tz_bj)
    start_bj = now_bj.replace(hour=0, minute=0, second=0, microsecond=0)
    tot_in = tot_cache = tot_out = steps = 0
    for path in glob.glob(os.path.join(BRAIN_ROOT, "*", ".system_generated", "logs", "transcript.jsonl")):
        try:
            if os.path.getmtime(path) < start_bj.timestamp() - 3600:
                continue
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if "output_tokens" not in line:
                        continue
                    d = json.loads(line)
                    ca = d.get("created_at") or ""
                    if not ca:
                        continue
                    dt = datetime.datetime.fromisoformat(ca.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=datetime.timezone.utc)
                    if dt.astimezone(tz_bj) < start_bj:
                        continue
                    tot_in += int(d.get("input_tokens") or 0)
                    tot_cache += int(d.get("cache_read_tokens") or 0)
                    tot_out += int(d.get("output_tokens") or 0)
                    steps += 1
        except Exception:
            continue

    total = tot_in + tot_cache + tot_out
    hit_pct = (tot_cache * 100.0 / total) if total > 0 else 0.0
    return (
        f"[0-Token 条件反射秒查] 今日（{today}）账本：\n"
        f"- 发消息：共 {msg_tot} 条（私聊 {priv_cnt} / 群聊 {grp_cnt}）\n"
        f"- Token：{steps} 步调用，总吞吐 {total/1e4:.1f} 万（缓存命中 {hit_pct:.1f}%），"
        f"实算新输入 {tot_in/1e4:.1f} 万 + 输出 {tot_out/1e4:.1f} 万"
    )


def _toggle_group_pause(group_id: int, pause: bool) -> str:
    if not group_id:
        return "未配置目标群"
    with open(BRAIN_CFG, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    paused = [int(g) for g in (cfg.get("paused_groups") or [])]
    if pause:
        if group_id not in paused:
            paused.append(group_id)
    else:
        paused = [g for g in paused if g != group_id]
    cfg["paused_groups"] = paused
    tmp = BRAIN_CFG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, BRAIN_CFG)
    state = "已热暂停静音" if pause else "已热恢复接管"
    return f"[0-Token 条件反射秒切] 群 {group_id} {state}，无需重启机器人即刻生效啦主人！"


def _handle_regression() -> str:
    cp = subprocess.run(
        [sys.executable, REGRESSION_SCRIPT],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        creationflags=NO_WIN,
    )
    tail = "\n".join((cp.stdout or cp.stderr or "").strip().splitlines()[-8:])
    tag = "全部验绿" if cp.returncode == 0 else "发现异常"
    return f"[0-Token 回归自检 · {tag}]\n{tail}"


def _handle_evolve_report() -> str:
    if os.path.exists(EVOLVE_SCRIPT):
        subprocess.run(
            [sys.executable, EVOLVE_SCRIPT],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=NO_WIN,
        )
    if not os.path.exists(EVOLVE_REPORT):
        return "[0-Token 自省报告] 暂无最新夜间自省报告。"
    with open(EVOLVE_REPORT, "r", encoding="utf-8") as f:
        txt = f.read().strip()
    return "[0-Token 夜间自省提案]\n" + txt[:850]


def _handle_local_weather(query_text: str = "") -> str:
    import weather_service
    return weather_service.format_group_instant_weather(query_text)


# 精确条件反射规则表（严格锚定整句，绝不误伤正常聊天）
_RULES: list[tuple[re.Pattern, object]] = [
    (re.compile(r"^(?:查|看)?(?:一下)?(?:电脑)?(?:电量|电池状态|电池)$"), lambda m: _handle_battery()),
    (re.compile(r"^(?:查|看)?(?:一下)?(?:系统|进程|星辉)(?:状态|进程)$"), lambda m: _handle_status()),
    (re.compile(r"^(?:查|看)?(?:一下)?今日(?:统计|账本|token|消息)$", re.I), lambda m: _handle_today_stats()),
    (re.compile(r"^暂停天气订阅群$"), lambda m: _toggle_group_pause(WEATHER_GROUP_ID, True)),
    (re.compile(r"^恢复天气订阅群$"), lambda m: _toggle_group_pause(WEATHER_GROUP_ID, False)),
    (re.compile(r"^暂停群\s*(\d{6,12})$"), lambda m: _toggle_group_pause(int(m.group(1)), True)),
    (re.compile(r"^恢复群\s*(\d{6,12})$"), lambda m: _toggle_group_pause(int(m.group(1)), False)),
    (re.compile(r"^(?:跑|运行)?回归测试$|^系统自检$"), lambda m: _handle_regression()),
    (re.compile(r"^(?:查|看)?(?:夜间)?自省报告$"), lambda m: _handle_evolve_report()),
    (re.compile(r"^(?:查|看)?(?:一下)?(?:本地|今天|今日|明天)?天气(?:预报|怎么样)?$"), lambda m: "[0-Token 条件反射秒查]\n" + _handle_local_weather(m.group(0))),
]

_GROUP_WEATHER_RE = re.compile(
    r"^"
    r"(?:(?:查|看|播报)?(?:一下)?(?:本地|学校|今天|今日|明天)?天气(?:预报|怎么样|咋样)?|"
    r"(?:今天|明天)?(?:会)?下雨(?:吗|不|嘛))$",
    re.I,
)


def try_group_reflex(text: str, group_id: int | str | None) -> str | None:
    """天气订阅群 0-Token 天气速查反射：精准匹配短口令并带 30s 防刷屏冷却。"""
    try:
        gid = int(group_id or 0)
    except Exception:
        return None
    if not gid or gid != WEATHER_GROUP_ID:
        return None
    clean = re.sub(r"@\d{5,12}", "", text or "").strip().strip("？?！!。.~～")
    for alias in sorted(xc.config().get("aliases", []), key=len, reverse=True):
        if alias and clean.startswith(alias):
            clean = clean[len(alias):].lstrip("，, ")
            break
    if not clean or len(clean) > 20:
        return None
    if not _GROUP_WEATHER_RE.match(clean):
        return None
    now = time.time()
    last_ts = _last_group_weather_ts.get(gid, 0.0)
    if now - last_ts < _GROUP_WEATHER_COOLDOWN_SEC:
        return None
    try:
        reply = _handle_local_weather(clean)
        if reply:
            _last_group_weather_ts[gid] = now
            return reply
    except Exception as exc:
        print(f"[0-Token 群天气反射异常，回退大脑] {clean} -> {exc}")
    return None


def try_reflex(text: str, is_owner: bool = False, is_private: bool = False) -> str | None:
    """命中主人私聊精确条件反射口令时，返回纯文本回复；未命中或异常返回 None。"""
    if not (is_owner and is_private):
        return None
    clean = (text or "").strip().strip("？?！!。.")
    if not clean or len(clean) > 24:
        return None
    for pat, handler in _RULES:
        m = pat.match(clean)
        if m:
            try:
                return handler(m)
            except Exception as exc:
                print(f"[0-Token 条件反射回退] {clean} -> {exc}")
                return None
    return None
