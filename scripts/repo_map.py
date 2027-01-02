# -*- coding: utf-8 -*-
"""Zero-token AST Repo Map generator for XingHui v2.0.

Produces a compact overview of core modules, classes, and public function
signatures so contributors and coding agents verify real symbols before editing.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CORE_FILES = [
    "xh_config.py",
    "safety_guard.py",
    "task_guard.py",
    "gateway/protocol.py",
    "gateway/http_app.py",
    "gateway/plugins_hook.py",
    "gateway_queue.py",
    "xinghui_qq_bot.py",
    "openai_brain_adapter.py",
    "plugin_api.py",
    "plugin_manager.py",
    "mcp_bridge.py",
    "memory_v2.py",
    "chat_archive.py",
    "shared_memory.py",
    "web_console.py",
    "xinghui_cli.py",
    "plugins/builtin_ping.py",
    "plugins/builtin_mcp.py",
]


def _format_args(args: ast.arguments) -> str:
    parts: list[str] = []
    for a in args.posonlyargs + args.args:
        if a.arg == "self" or a.arg == "cls":
            continue
        parts.append(a.arg)
    if args.vararg:
        parts.append("*" + args.vararg.arg)
    elif args.kwonlyargs:
        parts.append("*")
    for a in args.kwonlyargs:
        parts.append(a.arg)
    if args.kwarg:
        parts.append("**" + args.kwarg.arg)
    return ", ".join(parts)


def generate_repo_map(root: Path = ROOT, files: list[str] | None = None) -> str:
    lines = ["# XingHui v2.0 Core Repo Map (Auto-Generated AST Signatures)", ""]
    for rel in (files or CORE_FILES):
        p = root / rel
        if not p.is_file():
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8-sig"), filename=rel)
        except SyntaxError:
            continue
        symbols: list[str] = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
                prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
                symbols.append(f"  - `{prefix}def {node.name}({_format_args(node.args)})`")
            elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                methods = [
                    n.name
                    for n in node.body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
                ]
                m_str = f" [{', '.join(methods[:6])}]" if methods else ""
                symbols.append(f"  - `class {node.name}`{m_str}")
        if symbols:
            lines.append(f"## `{rel}`")
            lines.extend(symbols)
            lines.append("")
    return "\n".join(lines).strip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate compact AST Repo Map")
    parser.add_argument("--write", type=Path, help="Optional output markdown path (e.g. docs/REPO_MAP.md)")
    args = parser.parse_args(argv)
    content = generate_repo_map()
    if args.write:
        out = args.write if args.write.is_absolute() else (ROOT / args.write)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content, encoding="utf-8")
        print(f"Wrote Repo Map -> {out} ({len(content.encode('utf-8'))} bytes)")
    else:
        print(content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
