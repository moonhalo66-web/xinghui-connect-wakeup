# -*- coding: utf-8 -*-
"""HTTP application factory, health endpoint builder, and bind-host resolution."""
from __future__ import annotations

import os
from typing import Any, Awaitable, Callable

from aiohttp import web

import plugin_manager
import xh_config as xc

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def resolve_bind_host(cfg: dict[str, Any] | None = None) -> str:
    """Resolve webhook bind host: env `XINGHUI_BIND_HOST` > config `webhook_host` > `127.0.0.1`."""
    cfg = cfg or {}
    return str(os.getenv("XINGHUI_BIND_HOST") or cfg.get("webhook_host") or "127.0.0.1").strip() or "127.0.0.1"


def build_health_payload(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a secret-free health payload for Docker HEALTHCHECK and probes."""
    if cfg is None:
        cfg = xc.config(required=False)
    pm = plugin_manager.get_plugin_manager()
    return {
        "status": "ok",
        "mode": cfg.get("mode", "basic"),
        "backend": xc.backend(cfg),
        "plugins_enabled": plugin_manager.plugins_enabled(cfg),
        "plugins": [p["name"] for p in pm.list_plugins()],
    }


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response(build_health_payload())


def create_gateway_app(
    *,
    onebot_handler: Handler,
    pre_speak_check_handler: Handler,
    pre_speak_ack_handler: Handler,
    health_handler: Handler = handle_health,
) -> web.Application:
    """Assemble the aiohttp gateway application with standard routes."""
    app = web.Application()
    app.router.add_get("/health", health_handler)
    app.router.add_post("/", onebot_handler)
    app.router.add_post("/internal/pre_speak_check", pre_speak_check_handler)
    app.router.add_post("/internal/pre_speak_ack", pre_speak_ack_handler)
    return app
