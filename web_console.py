# -*- coding: utf-8 -*-
"""Zero-Config Web Setup & Memory V2 Visual Console for XingHui.

Serves a self-contained web UI and JSON API for:
- Gateway status & health overview
- Guided configuration editing (`active_brain.json`, `persona.txt`, write-only `.env` keys)
- Memory V2 live inspection, search, ad-hoc notes, corrections, and anti-resurrection tombstones
- Plugin & MCP tool registry inventory
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

from aiohttp import web

import memory_v2
import plugin_manager
import xh_config as xc
from mcp_bridge import McpToolRegistry

CONSOLE_WEB_DIR = Path(__file__).resolve().parent / "console_web"
SECRET_ENV_KEYS = (
    "DEEPSEEK_API_KEY",
    "DASHSCOPE_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "ONEBOT_ACCESS_TOKEN",
    "ONEBOT_WEBHOOK_SECRET",
)
EDITABLE_CONFIG_FIELDS = (
    "mode",
    "brain_backend",
    "owner_qq",
    "bot_qq",
    "bot_name",
    "onebot_api",
    "qq_webhook_port",
    "enable_plugins",
    "enable_memory",
    "enable_proactive",
)


def _check_console_auth(request: web.Request) -> None:
    token = os.getenv("XINGHUI_CONSOLE_TOKEN", "").strip()
    if not token:
        return
    provided = request.headers.get("X-Console-Token", "").strip()
    auth = request.headers.get("Authorization", "").strip()
    if auth.lower().startswith("bearer "):
        provided = auth[7:].strip()
    if provided != token:
        raise web.HTTPUnauthorized(text=json.dumps({"ok": False, "error": "unauthorized"}), content_type="application/json")


def _upsert_env_keys(env_path: Path, updates: dict[str, str]) -> list[str]:
    """Safely update non-empty secret keys in `.env` without clobbering comments or other keys."""
    clean = {k: str(v).strip() for k, v in updates.items() if k in SECRET_ENV_KEYS and str(v).strip()}
    if not clean:
        return []
    lines = env_path.read_text(encoding="utf-8-sig").splitlines() if env_path.is_file() else []
    written: set[str] = set()
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        replaced = False
        for key, val in clean.items():
            if stripped.startswith(f"{key}=") or stripped.startswith(f"# {key}="):
                new_lines.append(f"{key}={val}")
                written.add(key)
                replaced = True
                break
        if not replaced:
            new_lines.append(line)
    for key, val in clean.items():
        if key not in written:
            new_lines.append(f"{key}={val}")
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return sorted(clean.keys())


def _secret_presence_map() -> dict[str, bool]:
    env_file_vals: dict[str, str] = {}
    env_path = xc.ROOT / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8-sig").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            env_file_vals[k.strip()] = v.strip()
    return {
        key: bool((os.getenv(key) or env_file_vals.get(key) or "").strip())
        for key in SECRET_ENV_KEYS
    }


async def handle_index(_: web.Request) -> web.Response:
    index_file = CONSOLE_WEB_DIR / "index.html"
    if not index_file.is_file():
        return web.Response(text="Console UI not found", status=404)
    return web.Response(text=index_file.read_text(encoding="utf-8"), content_type="text/html", charset="utf-8")


async def handle_status(request: web.Request) -> web.Response:
    _check_console_auth(request)
    cfg = xc.config(required=False)
    summary_text = memory_v2.load_summary_text()
    tombstones = memory_v2.load_tombstones()
    plugins = plugin_manager.PluginManager().inspect_directory()
    mcp_reg = McpToolRegistry.from_config()
    return web.json_response(
        {
            "ok": True,
            "mode": cfg.get("mode", "basic"),
            "backend": xc.backend(cfg),
            "bot_name": cfg.get("bot_name", "助手"),
            "plugins_enabled": plugin_manager.plugins_enabled(cfg),
            "plugins_count": len(plugins),
            "mcp_servers_count": len(mcp_reg.servers),
            "memory_v2": {
                "summary_bytes": memory_v2.utf8_len(summary_text),
                "max_bytes": memory_v2.MAX_SUMMARY_BYTES,
                "tombstones_count": len(tombstones),
            },
        }
    )


async def handle_get_config(request: web.Request) -> web.Response:
    _check_console_auth(request)
    cfg = xc.config(required=False)
    view = {k: cfg.get(k) for k in EDITABLE_CONFIG_FIELDS if k in cfg}
    return web.json_response(
        {
            "ok": True,
            "config": view,
            "persona": xc.persona(),
            "secrets_configured": _secret_presence_map(),
        }
    )


async def handle_post_config(request: web.Request) -> web.Response:
    _check_console_auth(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text=json.dumps({"ok": False, "error": "invalid payload"}), content_type="application/json")

    cfg = xc.config(required=False)
    if not cfg and (xc.CODE / "config.example.json").is_file():
        cfg = json.loads((xc.CODE / "config.example.json").read_text(encoding="utf-8"))

    updates = body.get("config") or {}
    if isinstance(updates, dict):
        for field in EDITABLE_CONFIG_FIELDS:
            if field not in updates:
                continue
            val = updates[field]
            if field in ("owner_qq", "bot_qq", "qq_webhook_port"):
                try:
                    val = int(val)
                except (TypeError, ValueError):
                    raise web.HTTPBadRequest(
                        text=json.dumps({"ok": False, "error": f"{field} must be an integer"}),
                        content_type="application/json",
                    ) from None
                if field == "qq_webhook_port" and not (1 <= val <= 65535):
                    raise web.HTTPBadRequest(
                        text=json.dumps({"ok": False, "error": "qq_webhook_port must be between 1 and 65535"}),
                        content_type="application/json",
                    )
            elif field in ("enable_plugins", "enable_memory", "enable_proactive"):
                val = bool(val)
            cfg[field] = val
        xc.CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if "persona" in body and isinstance(body["persona"], str):
        (xc.ROOT / "persona.txt").write_text(body["persona"].strip() + "\n", encoding="utf-8")

    updated_secrets: list[str] = []
    if isinstance(body.get("secrets"), dict):
        updated_secrets = _upsert_env_keys(xc.ROOT / ".env", body["secrets"])

    return web.json_response(
        {
            "ok": True,
            "updated_secrets": updated_secrets,
            "secrets_configured": _secret_presence_map(),
        }
    )


async def handle_get_memory(request: web.Request) -> web.Response:
    _check_console_auth(request)
    summary = memory_v2.load_summary_text()
    tombstones = memory_v2.load_tombstones()
    rdir = memory_v2._rollout_dir()
    rollouts = sorted([p.name for p in rdir.glob("*.md")]) if rdir.is_dir() else []
    return web.json_response(
        {
            "ok": True,
            "summary": summary,
            "bytes": memory_v2.utf8_len(summary),
            "max_bytes": memory_v2.MAX_SUMMARY_BYTES,
            "tombstones": tombstones,
            "rollout_files": rollouts[-20:],
        }
    )


async def handle_memory_note(request: web.Request) -> web.Response:
    _check_console_auth(request)
    body = await request.json()
    text = str((body or {}).get("text") or "").strip()
    section = str((body or {}).get("section") or "preferences").strip()
    if not text:
        raise web.HTTPBadRequest(text=json.dumps({"ok": False, "error": "text is required"}), content_type="application/json")
    res = await asyncio.to_thread(memory_v2.record_ad_hoc_note, text, section, False)
    return web.json_response({"ok": True, "result": res})


async def handle_memory_forget(request: web.Request) -> web.Response:
    _check_console_auth(request)
    body = await request.json()
    claim = str((body or {}).get("claim") or "").strip()
    reason = str((body or {}).get("reason") or "console").strip()
    if not claim:
        raise web.HTTPBadRequest(text=json.dumps({"ok": False, "error": "claim is required"}), content_type="application/json")
    res = await asyncio.to_thread(memory_v2.forget_memory, claim, reason, False)
    return web.json_response({"ok": True, "result": res})


async def handle_memory_correct(request: web.Request) -> web.Response:
    _check_console_auth(request)
    body = await request.json()
    old_claim = str((body or {}).get("old_claim") or "").strip()
    new_claim = str((body or {}).get("new_claim") or "").strip()
    if not old_claim or not new_claim:
        raise web.HTTPBadRequest(
            text=json.dumps({"ok": False, "error": "old_claim and new_claim are required"}),
            content_type="application/json",
        )
    res = await asyncio.to_thread(memory_v2.correct_memory, old_claim, new_claim)
    return web.json_response({"ok": True, "result": res})


async def handle_memory_search(request: web.Request) -> web.Response:
    _check_console_auth(request)
    query = request.query.get("q", "").strip()
    if not query:
        return web.json_response({"ok": True, "hits": []})
    hits = await asyncio.to_thread(memory_v2.search_rollouts, query, 10)
    return web.json_response({"ok": True, "hits": hits})


async def handle_plugins(request: web.Request) -> web.Response:
    _check_console_auth(request)
    cfg = xc.config(required=False)
    items = plugin_manager.PluginManager().inspect_directory()
    return web.json_response({"ok": True, "enabled": plugin_manager.plugins_enabled(cfg), "plugins": items})


async def handle_mcp(request: web.Request) -> web.Response:
    _check_console_auth(request)
    reg = McpToolRegistry.from_config()
    if request.query.get("refresh") == "1" and reg.servers:
        await reg.refresh()
    return web.json_response({"ok": True, **reg.snapshot()})


def create_console_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/status", handle_status)
    app.router.add_get("/api/config", handle_get_config)
    app.router.add_post("/api/config", handle_post_config)
    app.router.add_get("/api/memory", handle_get_memory)
    app.router.add_post("/api/memory/note", handle_memory_note)
    app.router.add_post("/api/memory/forget", handle_memory_forget)
    app.router.add_post("/api/memory/correct", handle_memory_correct)
    app.router.add_get("/api/memory/search", handle_memory_search)
    app.router.add_get("/api/plugins", handle_plugins)
    app.router.add_get("/api/mcp", handle_mcp)
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XingHui Zero-Config Web & Memory V2 Console")
    parser.add_argument("--host", default=os.getenv("XINGHUI_CONSOLE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("XINGHUI_CONSOLE_PORT", "8109")))
    args = parser.parse_args(argv)
    print(f"XingHui Web Console -> http://{args.host}:{args.port}/", flush=True)
    web.run_app(create_console_app(), host=args.host, port=args.port, print=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
