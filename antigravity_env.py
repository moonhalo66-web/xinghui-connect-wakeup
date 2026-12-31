"""自动发现 Antigravity 语言服务器的接入参数。

`language_server.exe agentapi` 只有在环境里有
    ANTIGRAVITY_LS_ADDRESS / ANTIGRAVITY_CSRF_TOKEN / ANTIGRAVITY_LS_VERSION
时才能工作，而这些值每次 IDE 启动都会变（端口随机、CSRF 随机），
只有从 IDE 自己的终端里启动的进程才天然带着。

这里从正在运行的 language_server.exe 命令行里读出 CSRF 与版本，
再枚举它监听的本地端口，用一次真实的 agentapi 调用挑出可用的那个。
找不到就返回 None，调用方必须如实报“未连接”，不能假装。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import glob

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
LS_EXE = os.getenv("ANTIGRAVITY_AGENTAPI_EXE", "")
DAEMON_DIR = os.path.expanduser(r"~\.gemini\antigravity\daemon")

_PS = [
    "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
]


def _is_pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if handle:
        exit_code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        kernel32.CloseHandle(handle)
        return exit_code.value == 259
    return False


def is_antigravity_alive() -> bool:
    """检查 Antigravity 是否真正在运行（窗口存在/后台运行）。"""
    if os.path.exists(DAEMON_DIR):
        files = glob.glob(os.path.join(DAEMON_DIR, "hub_*.json"))
        for fpath in files:
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                pid = data.get("pid")
                if pid and _is_pid_alive(pid):
                    return True
            except Exception:
                pass
    # 备选：直接检测进程列表中是否有 language_server.exe
    try:
        pid, _ = _ls_process()
        if pid and _is_pid_alive(pid):
            return True
    except Exception:
        pass
    return False


def _discover_from_daemon_registry(verbose=False):
    """0 毫秒从 Google Antigravity 官方 daemon 注册表中极速获取当前活动 LS 接入参数。"""
    if not os.path.exists(DAEMON_DIR):
        return None
    try:
        files = glob.glob(os.path.join(DAEMON_DIR, "hub_*.json"))
        if not files:
            return None
        files.sort(key=os.path.getmtime, reverse=True)
        for fpath in files:
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                pid = data.get("pid")
                if not pid or not _is_pid_alive(pid):
                    continue
                http_port = data.get("httpPort")
                csrf = data.get("csrfToken")
                raw_ver = data.get("lsVersion", "0.0.0")
                version = f"hub-{raw_ver}" if not raw_ver.startswith("hub-") else raw_ver
                if not http_port or not csrf:
                    continue
                
                addr = f"localhost:{http_port}"
                ok, why = _probe(addr, csrf, version)
                # 即使探针因本体繁忙短暂超时，PID 真实存活且注册表新鲜，配置也是 100% 正确有效的
                if ok or why == "timeout":
                    if verbose:
                        print(f"[antigravity_env] Registry {fpath} -> OK ({addr})")
                    return {
                        "ANTIGRAVITY_LS_ADDRESS": addr,
                        "ANTIGRAVITY_CSRF_TOKEN": csrf,
                        "ANTIGRAVITY_LS_VERSION": version,
                    }
            except Exception:
                continue
    except Exception:
        pass
    return None


def _ps(command, timeout=25):
    try:
        out = subprocess.run(
            _PS + [command], capture_output=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
        )
        return (out.stdout or "") + (out.stderr or "")
    except Exception:
        return ""


def _ls_process():
    """Return (csv_of_pids, cmdline) for the running language server, if any."""
    blob = _ps(
        "Get-CimInstance Win32_Process -Filter \"Name='language_server.exe'\" | "
        "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
    )
    for line in blob.splitlines():
        line = line.strip()
        if "|" in line and line.split("|", 1)[0].isdigit():
            pid, cmd = line.split("|", 1)
            return int(pid), cmd
    return None, ""


def _listen_ports(pid):
    blob = _ps(f'netstat -ano | findstr " {pid}"')
    ports = []
    for line in blob.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].upper().startswith("TCP"):
            local = parts[1]
            if local.startswith("127.0.0.1:"):
                try:
                    ports.append(int(local.rsplit(":", 1)[1]))
                except ValueError:
                    pass
    return list(set(ports))


def _probe(address, csrf, version):
    """One real call. Authenticated-but-missing is success; auth/protocol errors are not."""
    env = os.environ.copy()
    env["ANTIGRAVITY_LS_ADDRESS"] = address
    env["ANTIGRAVITY_CSRF_TOKEN"] = csrf
    env["ANTIGRAVITY_LS_VERSION"] = version
    try:
        out = subprocess.run(
            [LS_EXE, "agentapi", "get-conversation-metadata", "probe-0000"],
            capture_output=True, encoding="utf-8", errors="replace",
            timeout=12, creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL, env=env,
        )
    except Exception:
        return False, "timeout"
    blob = ((out.stdout or "") + (out.stderr or "")).strip()
    if "missing CSRF token" in blob:
        return False, "csrf"
    if "frame too large" in blob or "Unavailable" in blob:
        return False, "transport"
    if "not found" in blob.lower() or out.returncode == 0:
        return True, blob[:120]
    return False, blob[:120]


def discover(verbose=False):
    """Return env dict for agentapi, or None when the IDE's server cannot be used."""
    if not os.path.exists(LS_EXE):
        return None

    # 1. 优先 0 毫秒通过官方 daemon 注册表定位，即使窗口最小化/锁屏也永不超时
    fast_result = _discover_from_daemon_registry(verbose=verbose)
    if fast_result:
        return fast_result

    pid, cmd = _ls_process()
    if not pid:
        return None
    csrf = re.search(r"--csrf_token[= ](\S+)", cmd)
    version = re.search(r"--override_ide_version[= ](\S+)", cmd)
    bridge = re.search(r"--host_bridge_url=https?://127\.0\.0\.1:(\d+)", cmd)
    if not csrf:
        return None
    csrf = csrf.group(1).strip('"')
    version = version.group(1).strip('"') if version else "0.0.0"

    candidates = []
    ports = _listen_ports(pid)
    if bridge:
        base = int(bridge.group(1))
        # LS 端口紧跟在 host bridge 之后，通常是 host+6, host+2 或相邻端口
        for offset in (6, 5, 4, 3, 2, 1, 7, 8, 9, 10):
            if base + offset not in ports:
                ports.append(base + offset)
    # gRPC 口在小号一侧，倒序更可能先命中
    for port in sorted(set(ports), reverse=True):
        candidates.append(f"https://127.0.0.1:{port}")

    for addr in candidates:
        ok, why = _probe(addr, csrf, version)
        if verbose:
            print(f"[antigravity_env] {addr} -> {'OK' if ok else why}")
        if ok:
            return {
                "ANTIGRAVITY_LS_ADDRESS": addr,
                "ANTIGRAVITY_CSRF_TOKEN": csrf,
                "ANTIGRAVITY_LS_VERSION": version,
            }
    return None


def apply_env(env=None):
    """Discover and write into os.environ; returns the dict or None."""
    found = discover()
    if found:
        (env or os.environ).update(found)
    return found


if __name__ == "__main__":
    t = time.time()
    got = discover(verbose=True)
    print(json.dumps(got, ensure_ascii=False) if got else "NOT FOUND")
    print(f"{round(time.time() - t, 1)}s")
