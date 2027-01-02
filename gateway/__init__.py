# -*- coding: utf-8 -*-
"""Modular gateway package for XingHui OneBot v11 transport, HTTP app, and plugin hooks."""
from __future__ import annotations

from gateway.http_app import build_health_payload, create_gateway_app, handle_health, resolve_bind_host
from gateway.plugins_hook import init_plugins, run_incoming_plugins, shutdown_plugins
from gateway.protocol import (
    ParsedEvent,
    is_event_authorized,
    parse_onebot_payload,
    verify_onebot_signature,
)

__all__ = [
    "ParsedEvent",
    "build_health_payload",
    "create_gateway_app",
    "handle_health",
    "init_plugins",
    "is_event_authorized",
    "parse_onebot_payload",
    "resolve_bind_host",
    "run_incoming_plugins",
    "shutdown_plugins",
    "verify_onebot_signature",
]
