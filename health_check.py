# -*- coding: utf-8 -*-
r"""
星辉全系统一键体检工具 (health_check.py)
=======================================
快速巡检全链路健康度（零 PowerShell、零 TIME_WAIT、纯只读安全）：
- 11 大核心守护与端口在线状态
- 语音双引擎 VRAM 互斥一致性检查
- GPU 显存/温度、CPU/内存、D 盘可用空间、项目总占用
- 所有活跃会话 Token 水位与自动换窗守卫状态
- chat_archive.db 与 self-memory 数据库完整性与条数
- 提醒队列与主动关心状态

用法：
  python "health_check.py"          # 终端彩色摘要报告
  python "health_check.py" --json   # JSON 输出
  python "health_check.py" --qq     # 极简 QQ 私聊体检卡片文本
"""
from __future__ import annotations

import xh_config as xc

import json
import os
import sqlite3
import sys
import time

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = str(xc.ROOT)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import proc_utils

DATA_DIR = os.path.join(BASE_DIR, "data")


def _dir_size_mb(path: str) -> float:
    if not os.path.isdir(path):
        return 0.0
    tot = 0
    for dp, _, fns in os.walk(path):
        for fn in fns:
            try:
                tot += os.path.getsize(os.path.join(dp, fn))
            except Exception:
                pass
    return round(tot / 1024 / 1024, 1)


def _read_json(path: str) -> dict:
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        pass
    return {}


def collect_report() -> dict:
    ports = proc_utils.get_listening_ports(ttl=0.5)
    ve_cfg = _read_json(os.path.join(DATA_DIR, "voice_engine.json"))
    active_voice = str(ve_cfg.get("engine") or "cosyvoice").lower()

    cfg = xc.config()
    nap = xc.onebot_port()
    qq = cfg.get("qq_webhook_port", 8080)
    dy = cfg.get("douyin_api_port", 8081)
    bili = cfg.get("bilibili_api_port", 8082)
    services = {
        "guardian (:8109)": 8109 in ports,
        f"napcat (:{nap})": nap in ports,
        f"qq_bot (:{qq})": qq in ports,
        f"douyin (:{dy})": dy in ports,
        f"bilibili (:{bili})": bili in ports,
        "house (:8108)": 8108 in ports,
        "self_memory (:19335)": 19335 in ports,
        "indextts25 (:9882)": 9882 in ports,
        "cosyvoice (:9881)": 9881 in ports,
        "sovits (:9880)": 9880 in ports,
        "reminder_daemon": proc_utils.is_process_running("reminder_daemon.py"),
        "care_daemon": proc_utils.is_process_running("care_daemon.py"),
        "xinghui_pet": proc_utils.is_process_running("xinghui_pet.py"),
    }

    warnings: list[str] = []
    if active_voice == "cosyvoice" and services["sovits (:9880)"]:
        warnings.append("语音互斥告警: 配置为 cosyvoice，但 GPT-SoVITS (:9880) 仍在运行占显存")
    if active_voice == "sovits" and services["cosyvoice (:9881)"]:
        warnings.append("语音互斥告警: 配置为 sovits，但 CosyVoice3 (:9881) 仍在运行")
    for req_svc in (f"napcat (:{nap})", f"qq_bot (:{qq})"):
        if not services[req_svc]:
            warnings.append(f"核心服务离线: {req_svc}")

    gpu = proc_utils.get_gpu_stats(ttl=2.0)
    sys_stats = proc_utils.get_system_stats()
    if gpu.get("available") and gpu.get("vram_pct", 0) > 88:
        warnings.append(f"GPU 显存偏高: {gpu['vram_used_mb']}/{gpu['vram_total_mb']}MB ({gpu['vram_pct']}%)")

    # 会话 Token 水位
    sessions = []
    try:
        import auto_compact
        cfg = _read_json(os.path.join(BASE_DIR, "active_brain.json"))
        seen_master = False
        for rkey, cid in (cfg.get("sessions") or {}).items():
            if rkey == "private_" + str(cfg.get("owner_qq")) and seen_master:
                continue
            if rkey == "master":
                seen_master = True
            st = auto_compact.get_session_token_stats(str(cid))
            th = auto_compact._effective_threshold_for_route(rkey, cfg)
            sessions.append({"route": rkey, "tokens": st["ctx_tokens"], "threshold": th, "model": st["model"]})
    except Exception:
        pass

    # 数据库体检
    db_stats = {}
    for label, dbp, tbl in (
        ("chat_archive", os.path.join(DATA_DIR, "chat_archive.db"), "messages"),
        ("self_memory", str(xc.MEMORY / "selfmem.db"), "docs"),
    ):
        if os.path.exists(dbp):
            try:
                c = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=4)
                cnt = c.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                chk = c.execute("PRAGMA quick_check").fetchone()[0]
                c.close()
                db_stats[label] = {"ok": chk == "ok", "rows": cnt, "size_mb": round(os.path.getsize(dbp) / 1024 / 1024, 1)}
                if chk != "ok":
                    warnings.append(f"数据库校验异常: {label} ({chk})")
            except Exception as exc:
                db_stats[label] = {"ok": False, "error": str(exc)}
                warnings.append(f"数据库读取异常: {label}")

    disk = {
        "data_mb": _dir_size_mb(DATA_DIR),
        "music_mb": _dir_size_mb(os.path.join(BASE_DIR, "music")),
        "d_free_gb": sys_stats.get("disk_d_free_gb", 0),
    }

    # 待触发提醒数
    pending_reminders = 0
    try:
        import reminder
        pending_reminders = len(reminder.list_all(include_done=False))
    except Exception:
        pass

    return {
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "healthy": len(warnings) == 0,
        "warnings": warnings,
        "active_voice_engine": active_voice,
        "active_speaker": ve_cfg.get("speaker", ""),
        "services": services,
        "gpu": gpu,
        "system": sys_stats,
        "disk": disk,
        "db": db_stats,
        "sessions": sessions,
        "pending_reminders": pending_reminders,
    }


def format_text(rep: dict, compact: bool = False) -> str:
    on_cnt = sum(1 for v in rep["services"].values() if v)
    tot_cnt = len(rep["services"])
    g = rep["gpu"]
    s = rep["system"]
    status_str = "全绿健康" if rep["healthy"] else f"告警 {len(rep['warnings'])} 项"
    lines = [
        f"=== 星辉全系统体检 ({rep['checked_at']}) | {status_str} ===",
        f"服务在线: {on_cnt}/{tot_cnt} | 语音主力: {rep['active_voice_engine']} ({rep['active_speaker']})",
        f"显存/温度: {g.get('vram_used_mb',0)}/{g.get('vram_total_mb',0)}MB ({g.get('vram_pct',0)}%) · {g.get('temp_c',0)}°C | CPU {s.get('cpu_pct',0)}% · RAM {s.get('ram_pct',0)}%",
        f"磁盘占用: data={rep['disk']['data_mb']}MB | music={rep['disk']['music_mb']}MB | D盘剩余 {rep['disk']['d_free_gb']}GB",
        f"记忆档案: chat_archive={rep['db'].get('chat_archive',{}).get('rows',0)}条 | self_memory={rep['db'].get('self_memory',{}).get('rows',0)}条 | 待发提醒={rep['pending_reminders']}条",
    ]
    if not compact:
        lines.append("--- 服务明细 ---")
        for k, v in rep["services"].items():
            lines.append(f"  [{'ON ' if v else 'OFF'}] {k}")
        if rep["sessions"]:
            lines.append("--- 会话 Token ---")
            for ses in rep["sessions"]:
                lines.append(f"  {ses['route']:18s}: {ses['tokens']:,} / {ses['threshold']//1000}k ({ses['model']})")
    if rep["warnings"]:
        lines.append("--- 告警 ---")
        for w in rep["warnings"]:
            lines.append(f"  ! {w}")
    return "\n".join(lines)


def main() -> int:
    rep = collect_report()
    if "--json" in sys.argv:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    elif "--qq" in sys.argv:
        print(format_text(rep, compact=True))
    else:
        print(format_text(rep, compact=False))
    return 0 if rep["healthy"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
