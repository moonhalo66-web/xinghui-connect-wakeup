# -*- coding: utf-8 -*-
"""Unified command-line entry point for XingHui v2.0 (`python xinghui_cli.py` or `xinghui`)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import plugin_manager
import xh_config as xc

VERSION = "2.0.1"
ROOT = Path(__file__).resolve().parent


def _run_script(script_rel: str, extra_args: list[str] | None = None) -> int:
    cmd = [sys.executable, str(ROOT / script_rel), *(extra_args or [])]
    return subprocess.call(cmd, cwd=str(ROOT))


def _cmd_version(args: argparse.Namespace) -> int:
    payload = {
        "name": "xinghui-connect-wakeup",
        "version": VERSION,
        "python": sys.version.split()[0],
        "plugin_api": plugin_manager.PLUGIN_API_VERSION,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"xinghui-connect-wakeup v{VERSION} (Python {payload['python']}, Plugin API v{payload['plugin_api']})")
    return 0


def _cmd_plugins(args: argparse.Namespace) -> int:
    cfg = xc.config(required=False)
    pm = plugin_manager.PluginManager(plugins_dir=Path(args.dir) if args.dir else None)
    items = pm.inspect_directory()
    if args.json:
        print(json.dumps({"enabled": plugin_manager.plugins_enabled(cfg), "plugins": items}, ensure_ascii=False, indent=2))
        return 0
    print(f"Plugins enabled: {plugin_manager.plugins_enabled(cfg)} | Discovered: {len(items)}")
    for item in items:
        cmds = ", ".join(f"/{c}" for c in item.get("commands") or [])
        suffix = f" [{cmds}]" if cmds else ""
        print(f"  - {item['name']} v{item['version']} ({item['kind']}, priority={item['priority']}){suffix}")
    return 0


def _cmd_audit(_: argparse.Namespace) -> int:
    rc_reg = _run_script("scripts/regression_check.py")
    rc_static = _run_script("scripts/static_gate.py")
    rc_priv = _run_script("scripts/privacy_audit.py")
    return 0 if (rc_reg == 0 and rc_static == 0 and rc_priv == 0) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xinghui",
        description="Unified CLI for XingHui gateway, plugins, Memory V2, archive, diagnostics, and audits.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ver = sub.add_parser("version", help="Show version and runtime metadata")
    p_ver.add_argument("--json", action="store_true", help="Output JSON")
    p_ver.set_defaults(func=_cmd_version)

    p_run = sub.add_parser("run", help="Start the QQ OneBot v11 gateway")
    p_run.set_defaults(func=lambda _: _run_script("xinghui_qq_bot.py"))

    p_con = sub.add_parser("console", help="Start the Zero-Config Web & Memory V2 Visual Console")
    p_con.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_con.add_argument("--port", type=int, default=8109, help="Bind port (default: 8109)")
    p_con.set_defaults(func=lambda a: _run_script("web_console.py", ["--host", a.host, "--port", str(a.port)]))

    p_check = sub.add_parser("check", help="Offline configuration and import check")
    p_check.set_defaults(func=lambda _: _run_script("setup_local.py", ["check"]))

    p_doc = sub.add_parser("doctor", help="Check OneBot login, model endpoint, and port readiness")
    p_doc.set_defaults(func=lambda _: _run_script("setup_local.py", ["doctor"]))

    p_cfg = sub.add_parser("configure", help="Interactive local account and model setup wizard")
    p_cfg.set_defaults(func=lambda _: _run_script("setup_local.py", ["configure"]))

    p_plg = sub.add_parser("plugins", help="List discovered plugins and commands")
    p_plg.add_argument("--dir", help="Override plugins directory")
    p_plg.add_argument("--json", action="store_true", help="Output JSON")
    p_plg.set_defaults(func=_cmd_plugins)

    p_mem = sub.add_parser("memory", help="Forward subcommands to Memory V2 (e.g. show, note, search)")
    p_mem.add_argument("mem_args", nargs=argparse.REMAINDER, help="Arguments passed to memory_v2.py")
    p_mem.set_defaults(func=lambda a: _run_script("memory_v2.py", a.mem_args or ["show"]))

    p_arc = sub.add_parser("archive", help="Forward subcommands to Layer-2 SQLite FTS5 archive (describe, search, window)")
    p_arc.add_argument("arc_args", nargs=argparse.REMAINDER, help="Arguments passed to chat_archive.py")
    p_arc.set_defaults(func=lambda a: _run_script("chat_archive.py", a.arc_args or ["describe"]))

    p_aud = sub.add_parser("audit", help="Run regression checks, AST static gate, and privacy audit")
    p_aud.set_defaults(func=_cmd_audit)

    p_map = sub.add_parser("map", help="Generate compact AST Repo Map of core module signatures")
    p_map.add_argument("--write", help="Optional output markdown file path")
    p_map.set_defaults(func=lambda a: _run_script("scripts/repo_map.py", ["--write", a.write] if a.write else []))

    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "memory":
        return int(_run_script("memory_v2.py", raw_argv[1:] or ["show"]))
    if raw_argv and raw_argv[0] == "archive":
        return int(_run_script("chat_archive.py", raw_argv[1:] or ["describe"]))
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
