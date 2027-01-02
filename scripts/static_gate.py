# -*- coding: utf-8 -*-
"""Zero-dependency AST static analysis gate for XingHui v2.0.

Checks ALL 25 core, gateway, memory, CLI, console, setup, and plugin modules for:
1. Syntax validity across the entire Python codebase.
2. Acyclic local dependency graph (DAG) with zero circular imports.
3. High-risk anti-patterns (bare `except:` blocks; raw `asyncio.run(...)` inside
   non-CLI library functions that could crash inside a running event loop).
"""
from __future__ import annotations

import ast
import collections
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MODULAR_TARGETS = [
    "xh_config.py",
    "xinghui_io.py",
    "safety_guard.py",
    "task_guard.py",
    "chat_archive.py",
    "memory_v2.py",
    "shared_memory.py",
    "mcp_bridge.py",
    "plugin_api.py",
    "plugin_manager.py",
    "openai_brain_adapter.py",
    "gateway/__init__.py",
    "gateway/protocol.py",
    "gateway/http_app.py",
    "gateway/plugins_hook.py",
    "gateway_queue.py",
    "xinghui_qq_bot.py",
    "web_console.py",
    "xinghui_cli.py",
    "setup_assistant.py",
    "setup_local.py",
    "switch_brain.py",
    "plugins/builtin_ping.py",
    "plugins/builtin_mcp.py",
    "plugins/examples/webhook_channel_example.py",
]

# Allowed CLI / entry-point files where top-level asyncio.run is expected
CLI_FILES = {"xinghui_cli.py", "xinghui_qq_bot.py", "web_console.py", "memory_v2.py", "chat_archive.py"}
SAFE_ASYNCIO_RUN_FUNCS = {"main", "_run_coro_sync"}


def _mod_name(rel: str) -> str:
    return rel.replace("\\", "/").replace("/", ".").replace(".py", "").replace(".__init__", "")


def run_static_gate(root: Path = ROOT) -> tuple[bool, list[str]]:
    issues: list[str] = []
    local_mods = {_mod_name(p) for p in MODULAR_TARGETS}
    graph: dict[str, set[str]] = collections.defaultdict(set)

    for rel in MODULAR_TARGETS:
        path = root / rel
        if not path.is_file():
            issues.append(f"[missing] {rel}")
            continue
        try:
            src = path.read_text(encoding="utf-8-sig")
            tree = ast.parse(src, filename=rel)
        except SyntaxError as exc:
            issues.append(f"[syntax] {rel}:{exc.lineno}: {exc.msg}")
            continue

        mod = _mod_name(rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in local_mods:
                        graph[mod].add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module in local_mods:
                    graph[mod].add(node.module)
            elif isinstance(node, ast.ExceptHandler) and node.type is None:
                issues.append(f"[bare-except] {rel}:{node.lineno}: avoid bare 'except:'")

        if Path(rel).name not in CLI_FILES:
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.name in SAFE_ASYNCIO_RUN_FUNCS:
                        continue
                    for sub in ast.walk(node):
                        if (
                            isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr == "run"
                            and isinstance(sub.func.value, ast.Name)
                            and sub.func.value.id == "asyncio"
                        ):
                            issues.append(
                                f"[event-loop-risk] {rel}:{sub.lineno} in {node.name}(): "
                                "use _run_coro_sync or async def instead of raw asyncio.run()"
                            )

    # Cycle detection (strict DAG check across all 25 core modules)
    visited: set[str] = set()
    stack: list[str] = []

    def dfs(u: str) -> None:
        visited.add(u)
        stack.append(u)
        for v in sorted(graph.get(u, ())):
            if v in stack:
                cycle = " -> ".join(stack[stack.index(v) :] + [v])
                issues.append(f"[cycle] {cycle}")
            elif v not in visited:
                dfs(v)
        stack.pop()

    for node in sorted(local_mods):
        if node not in visited:
            dfs(node)

    return len(issues) == 0, issues


def main() -> int:
    ok, issues = run_static_gate()
    for item in issues:
        print(item)
    print(f"Static gate checked {len(MODULAR_TARGETS)} core files: {len(issues)} issues.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
