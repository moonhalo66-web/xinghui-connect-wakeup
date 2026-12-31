# -*- coding: utf-8 -*-
r"""
星辉极轻量进程、端口与算力工具箱 (proc_utils.py)
================================================
彻底替代反复拉起 `powershell.exe -Command Get-CimInstance` 的高开销写法：
- 基于 psutil 实现毫秒级、零子进程句柄的进程巡检与精准清理，根治 WinError 10055 套接字/句柄耗尽风险；
- 提供标准 WMI Win32_Process.Create / CREATE_BREAKAWAY_FROM_JOB 静默守护启动；
- 提供带 5 秒缓存的 GPU 显存/温度采样与重型后台任务（训练/微调/下载）识别。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time

try:
    import psutil
except Exception:
    psutil = None

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0
CREATE_BREAKAWAY_FROM_JOB = 0x01000000 if os.name == "nt" else 0

_gpu_cache_lock = threading.Lock()
_gpu_cache: dict = {"ts": 0.0, "data": None}
_port_cache_lock = threading.Lock()
_port_cache: dict = {"ts": 0.0, "ports": set()}

# 匹配正在运行的训练、微调、长耗时计算任务关键字
HEAVY_JOB_KEYWORDS = (
    "train", "finetune", "lora", "s1_train", "s2_train", "cosyvoice/bin/train",
    "deepspeed", "accelerate", "torchrun", "gpt_sovits/s1", "gpt_sovits/s2",
    "prepare_datasets", "download_ultimate", "uvr", "demucs",
)

# 匹配正在执行的画图、抓参考图、动图、唱歌、视频解析等在途媒体任务（换窗时必须避让防丢图）
ACTIVE_MEDIA_TASK_KEYWORDS = (
    "chatgpt_painter.py", "comfy_painter.py", "chatgpt_animate.py",
    "sing_song.py", "video_analyzer.py", "api_painter.py",
)


def get_listening_ports(ttl: float = 1.0) -> set[int]:
    """基于 psutil 零套接字快照获取本机所有 LISTEN 端口，彻底杜绝 connect_ex 产生的 TIME_WAIT 堆积。"""
    now = time.time()
    with _port_cache_lock:
        if (now - _port_cache["ts"]) < ttl and _port_cache["ports"]:
            return set(_port_cache["ports"])
    ports: set[int] = set()
    if psutil is not None:
        try:
            for c in psutil.net_connections(kind="inet"):
                if c.status == psutil.CONN_LISTEN and c.laddr:
                    ports.add(int(c.laddr.port))
        except Exception:
            ports = set()
    with _port_cache_lock:
        _port_cache["ts"] = now
        _port_cache["ports"] = set(ports)
    return ports


def is_port_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    p = int(port)
    if host in ("127.0.0.1", "localhost", "0.0.0.0", ""):
        ports = get_listening_ports()
        if ports:
            return p in ports
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, p)) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def find_processes(keyword: str, exclude_self: bool = True) -> list[dict]:
    """零子进程查找命令行包含 keyword 的运行中进程（大小写不敏感）。"""
    kw = (keyword or "").strip().lower()
    if not kw:
        return []
    my_pid = os.getpid()
    matches: list[dict] = []

    if psutil is not None:
        for proc in psutil.process_iter(["pid", "name", "cmdline", "create_time", "memory_info"]):
            try:
                info = proc.info
                pid = int(info.get("pid") or 0)
                if exclude_self and pid == my_pid:
                    continue
                name = (info.get("name") or "").lower()
                if name in ("powershell.exe", "pwsh.exe", "conhost.exe"):
                    continue
                cmd_list = info.get("cmdline") or []
                cmd_str = " ".join(str(x) for x in cmd_list)
                if kw in cmd_str.lower() or kw in name:
                    mem_mb = round((info["memory_info"].rss / 1024 / 1024), 1) if info.get("memory_info") else 0.0
                    matches.append({
                        "pid": pid,
                        "name": info.get("name") or "",
                        "cmdline": cmd_str,
                        "create_time": float(info.get("create_time") or 0.0),
                        "rss_mb": mem_mb,
                    })
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
            except Exception:
                continue
        return matches

    # 极端无 psutil 兜底
    try:
        ps = (
            "Get-CimInstance Win32_Process | "
            f"Where-Object {{ $_.Name -ne 'powershell.exe' -and $_.ProcessId -ne $PID -and $_.CommandLine -like '*{keyword}*' }} | "
            "Select-Object -ExpandProperty ProcessId"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=6, creationflags=CREATE_NO_WINDOW,
        )
        for ln in (res.stdout or "").splitlines():
            ln = ln.strip()
            if ln.isdigit():
                matches.append({"pid": int(ln), "name": "", "cmdline": keyword, "create_time": 0.0, "rss_mb": 0.0})
    except Exception:
        pass
    return matches


def is_process_running(keyword: str) -> bool:
    return bool(find_processes(keyword))


def spawn_silent(
    cmd: list[str],
    log_path: str | None = None,
    strip_proxy: bool = False,
    cwd: str | None = None,
) -> int:
    """无黑框脱离 Job Object 静默拉起守护子进程，返回 PID（失败返回 0）。"""
    env = os.environ.copy()
    if strip_proxy:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env.pop(k, None)
    work_dir = cwd or os.getcwd()
    f = None
    try:
        if log_path:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            f = open(log_path, "a", encoding="utf-8", errors="replace")
        stdout_target = f if f else subprocess.DEVNULL
        stderr_target = f if f else subprocess.DEVNULL
        try:
            p = subprocess.Popen(
                cmd,
                cwd=work_dir,
                stdout=stdout_target,
                stderr=stderr_target,
                stdin=subprocess.DEVNULL,
                env=env,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB,
            )
        except OSError:
            p = subprocess.Popen(
                cmd,
                cwd=work_dir,
                stdout=stdout_target,
                stderr=stderr_target,
                stdin=subprocess.DEVNULL,
                env=env,
                creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            )
        return int(p.pid)
    except Exception:
        return 0
    finally:
        if f is not None:
            try:
                f.close()
            except Exception:
                pass


def spawn_wmi_detached(cmd_line: str, cwd: str) -> tuple[bool, int]:
    """通过 Windows WMI Win32_Process.Create 彻底脱离父进程树启动常驻守护（绝不用 Start-Process）。"""
    if os.name != "nt":
        return False, 0
    escaped_cmd = cmd_line.replace("'", "''")
    escaped_cwd = cwd.replace("'", "''")
    ps = (
        "$si = ([wmiclass]'Win32_ProcessStartup').CreateInstance(); "
        "$si.ShowWindow = 0; "
        f"$res = ([wmiclass]'Win32_Process').Create('{escaped_cmd}', '{escaped_cwd}', $si); "
        "Write-Output \"$($res.ReturnValue)|$($res.ProcessId)\""
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=10, creationflags=CREATE_NO_WINDOW,
        )
        out = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else ""
        if "|" in out:
            rv, pid = out.split("|", 1)
            return rv.strip() == "0", int(pid.strip() or 0)
    except Exception:
        pass
    return False, 0


def get_gpu_stats(ttl: float = 5.0) -> dict:
    """读取 NVIDIA 显卡状态（带 5 秒缓存），返回显存占用/总量/利用率/温度。"""
    now = time.time()
    with _gpu_cache_lock:
        if _gpu_cache["data"] is not None and (now - _gpu_cache["ts"]) < ttl:
            return dict(_gpu_cache["data"])

    data = {"available": False, "vram_used_mb": 0, "vram_total_mb": 0, "vram_pct": 0.0, "gpu_util_pct": 0, "temp_c": 0}
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used,memory.total,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True, text=True, timeout=3, creationflags=CREATE_NO_WINDOW,
        )
        line = (res.stdout or "").strip().splitlines()[0] if (res.stdout or "").strip() else ""
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 4:
            used = int(float(parts[0]))
            total = int(float(parts[1]))
            util = int(float(parts[2]))
            temp = int(float(parts[3]))
            data = {
                "available": True,
                "vram_used_mb": used,
                "vram_total_mb": total,
                "vram_pct": round((used / max(1, total)) * 100.0, 1),
                "gpu_util_pct": util,
                "temp_c": temp,
            }
    except Exception:
        pass

    with _gpu_cache_lock:
        _gpu_cache["ts"] = now
        _gpu_cache["data"] = dict(data)
    return data


def detect_heavy_training_processes() -> list[dict]:
    """检测当前是否有正在运行的模型训练/微调/数据预处理等长耗时任务进程（排除常驻 TTS 服务）。"""
    found: list[dict] = []
    if psutil is None:
        return found
    my_pid = os.getpid()
    for proc in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
        try:
            info = proc.info
            pid = int(info.get("pid") or 0)
            if pid == my_pid:
                continue
            name = (info.get("name") or "").lower()
            if "python" not in name:
                continue
            cmd = " ".join(str(x) for x in (info.get("cmdline") or []))
            low = cmd.lower()
            # 排除已知常驻服务
            if any(svc in low for svc in ("xinghui_", "api_v2.py", "cosyvoice_server.py", "reminder_daemon", "care_daemon", "douyin_manager", "bilibili_manager")):
                continue
            if any(kw in low for kw in HEAVY_JOB_KEYWORDS):
                found.append({"pid": pid, "name": info.get("name") or "", "cmdline": cmd[:220]})
        except Exception:
            continue
    return found


def detect_active_media_tasks() -> list[dict]:
    """检测当前是否有正在执行的画图/动图/唱歌/视频解析等在途媒体任务，防止换窗截断回调丢图。"""
    found: list[dict] = []
    if psutil is None:
        return found
    my_pid = os.getpid()
    for proc in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
        try:
            info = proc.info
            pid = int(info.get("pid") or 0)
            if pid == my_pid:
                continue
            name = (info.get("name") or "").lower()
            if "python" not in name:
                continue
            cmd = " ".join(str(x) for x in (info.get("cmdline") or []))
            low = cmd.lower()
            if any(svc in low for svc in ("xinghui_", "auto_compact.py", "reminder_daemon", "care_daemon")):
                continue
            for kw in ACTIVE_MEDIA_TASK_KEYWORDS:
                if kw in low:
                    found.append({"pid": pid, "task": kw, "cmdline": cmd[:220]})
                    break
        except Exception:
            continue
    return found


def get_system_stats() -> dict:
    """返回 CPU、内存与磁盘 D: 概览（供小屋仪表盘与体检工具使用）。"""
    out = {"cpu_pct": 0.0, "ram_used_gb": 0.0, "ram_total_gb": 0.0, "ram_pct": 0.0, "disk_d_free_gb": 0.0, "disk_d_pct": 0.0}
    if psutil is None:
        return out
    try:
        out["cpu_pct"] = round(float(psutil.cpu_percent(interval=0.05)), 1)
        vm = psutil.virtual_memory()
        out["ram_used_gb"] = round(vm.used / (1024 ** 3), 2)
        out["ram_total_gb"] = round(vm.total / (1024 ** 3), 2)
        out["ram_pct"] = round(float(vm.percent), 1)
        du = psutil.disk_usage(os.path.abspath(os.path.dirname(__file__)))
        out["disk_d_free_gb"] = round(du.free / (1024 ** 3), 1)
        out["disk_d_pct"] = round(float(du.percent), 1)
    except Exception:
        pass
    return out
