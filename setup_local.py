"""Offline installation, configuration checks and isolated local memory launcher."""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlparse

import xh_config as xc


def init():
    xc.ROOT.mkdir(exist_ok=True, parents=True)
    for src, dst in [("config.example.json", "active_brain.json"), (".env.example", ".env"),
                     ("persona.example.txt", "persona.txt")]:
        try:
            with (xc.ROOT / dst).open("xb") as out:
                out.write((xc.CODE / src).read_bytes())
            print("已创建", dst)
        except FileExistsError:
            print("保留已有文件", dst)


def check():
    cfg = xc.config(required=True)
    xc.validate(cfg)
    from setup_assistant import optional_checks
    optional_checks(cfg)
    import xinghui_qq_bot
    import speak
    import xinghui_guardian
    xinghui_guardian.services(cfg)
    print("配置及核心导入通过，未连接外部服务。")
    print("QQ", cfg.get("mode", "basic"), xc.backend(cfg))
    print("Webhook", "http://127.0.0.1:%d/" % cfg.get("qq_webhook_port", 8080))
    print("OneBot 端口", xc.onebot_port())
    if cfg.get("enable_memory") and not (xc.MEMORY / "selfmem.db").exists():
        raise ValueError("请先运行 python setup_local.py memory-init")


def memory(action):
    node = shutil.which("node")
    if not node or int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) < 24:
        raise ValueError("可选记忆服务需要 Node.js 24+")
    src = xc.CODE / "self-memory"
    plugin = src / "shadow-plugin"
    root = xc.MEMORY
    db = root / "selfmem.db"
    api = urlparse(os.getenv("SELF_MEMORY_API") or "http://127.0.0.1:19335")
    if api.scheme != "http" or api.hostname != "127.0.0.1" or not api.port:
        raise ValueError("SELF_MEMORY_API 应为 http://127.0.0.1:端口")
    env = dict(os.environ, SELF_MEMORY_ROOT=str(root), SELF_MEMORY_DB=str(db),
               SELF_MEMORY_CONFIG_DIR=str(root / "shadow-plugin"),
               SELF_MEMORY_PYTHON=sys.executable, PYTHONUTF8="1")
    if action == "memory-init":
        (root / "shadow-plugin").mkdir(parents=True, exist_ok=True)
        target = root / "shadow-plugin/config.json"
        if not target.exists():
            shutil.copyfile(plugin / "config.example.json", target)
        if db.exists():
            print("保留已有数据库，不重建")
            return
        with tempfile.TemporaryDirectory() as empty:
            subprocess.run([sys.executable, str(src / "ingest.py"), "--src", empty, "--db", str(db)],
                           env=env, check=True)
        return
    if not db.exists():
        raise ValueError("请先运行 python setup_local.py memory-init")
    cmd = [node, str(plugin / "mcp-server.mjs")] if action == "mcp" else [
        node, str(plugin / "server.mjs"), str(api.port)]
    if os.name == "nt":
        # Inherit the terminal for stdio MCP, including stdin.
        raise SystemExit(subprocess.call(cmd, env=env))
    os.execve(node, cmd, env)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "configure", "check", "doctor", "memory-init", "memory-server", "mcp"))
    action = parser.parse_args().action
    try:
        if action == "init":
            init()
        elif action == "configure":
            from setup_assistant import configure
            init()
            configure()
        elif action in ("check", "doctor"):
            check()
            if action == "doctor":
                from setup_assistant import doctor
                doctor()
        else:
            memory(action)
    except (ValueError, OSError, ImportError, EOFError, subprocess.CalledProcessError) as exc:
        sys.exit(f"未完成，{exc}")
