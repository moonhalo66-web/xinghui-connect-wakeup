"""Supervise only explicitly selected child processes. External services are observation-only."""
import socket
import subprocess
import sys
import time

import proc_utils
import xh_config as xc
from xinghui_io import save_json


def services(cfg):
    known = {
        "qq": ("xinghui_qq_bot.py", cfg.get("qq_webhook_port", 8080)),
        "house": ("xinghui_house_server.py", 8108),
        "reminder": ("reminder_daemon.py", None),
        "care": ("care_daemon.py", None),
        "bilibili": ("bilibili_manager.py", cfg.get("bilibili_api_port", 8082)),
        "douyin": ("douyin_manager.py", cfg.get("douyin_api_port", 8081)),
    }
    selected = {}
    for name in cfg.get("guardian_services", ["qq"]):
        if name not in known:
            raise ValueError("未知守护服务 " + str(name))
        if name in {"bilibili", "douyin"} and not cfg.get("enable_" + name):
            raise ValueError("请先启用 " + name)
        if name == "care" and not cfg.get("enable_proactive"):
            raise ValueError("请先开启 enable_proactive")
        selected[name] = known[name]
    return selected


def launch(script):
    with (xc.DATA / (script + ".log")).open("ab") as log:
        return subprocess.Popen([sys.executable, "-u", str(xc.CODE / script)], cwd=xc.CODE,
                                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def run():
    cfg = xc.config(required=True)
    xc.validate(cfg)
    selected = services(cfg)
    xc.DATA.mkdir(parents=True, exist_ok=True)
    alive, last = {}, {}
    with socket.socket() as lock:
        lock.bind(("127.0.0.1", 8109))
        lock.listen()
        lock.settimeout(0.1)
        try:
            while True:
                ports = proc_utils.get_listening_ports()
                for name, (script, port) in selected.items():
                    flag = xc.DATA / ("restart-" + name)
                    child = alive.get(name)
                    if flag.exists():
                        flag.unlink()
                        if child is not None:
                            stop(child)
                    if child is not None and child.poll() is None:
                        continue
                    if port and (port in ports or proc_utils.is_port_listening(port)):
                        continue
                    if time.monotonic() - last.get(name, -100) >= 20:
                        alive[name] = launch(script)
                        last[name] = time.monotonic()
                save_json(xc.DATA / "guardian_status.json", {
                    "ts": time.time(), "napcat": xc.onebot_port() in ports,
                    "owned": [k for k, v in alive.items() if v.poll() is None]})
                try:
                    conn, _ = lock.accept()
                    conn.close()
                except socket.timeout:
                    pass
                time.sleep(3)
        finally:
            for child in alive.values():
                stop(child)


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
