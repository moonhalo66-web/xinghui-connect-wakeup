# -*- coding: utf-8 -*-
"""Plugin pipeline lifecycle and incoming message dispatch bridge for the gateway."""
from __future__ import annotations

import asyncio
from typing import Any

import plugin_manager


async def init_plugins(cfg: dict[str, Any]) -> list[str]:
    """Load configured plugins when `enable_plugins` is active."""
    pm = plugin_manager.get_plugin_manager()
    if not plugin_manager.plugins_enabled(cfg):
        return []
    allow_list = cfg.get("enabled_plugins") if isinstance(cfg.get("enabled_plugins"), list) else None
    loaded = await pm.load_from_directory(cfg, allow_list=allow_list or None)
    if loaded:
        print(f"[plugins] loaded {len(loaded)}: {', '.join(loaded)}", flush=True)
    return loaded


async def shutdown_plugins() -> None:
    """Gracefully unload all active plugins on gateway shutdown."""
    pm = plugin_manager.get_plugin_manager()
    if pm.plugins:
        await pm.shutdown()


async def run_incoming_plugins(
    data: dict[str, Any],
    cfg: dict[str, Any],
    *,
    group_id: int,
    user_id: int,
) -> tuple[bool, dict[str, Any]]:
    """Run enabled plugins on an incoming OneBot message.

    Returns `(handled, updated_data)`:
    - If `handled` is True, the caller should return immediately (reply already sent if non-empty).
    - Otherwise, `updated_data` carries any text modifications made by non-blocking hooks.
    """
    if not plugin_manager.plugins_enabled(cfg):
        return False, data
    pm = plugin_manager.get_plugin_manager()
    if not pm.plugins:
        return False, data

    p_event = plugin_manager.normalize_onebot_event(data, cfg)
    p_res = await pm.dispatch_event(p_event, cfg)
    if p_res.handled:
        if p_res.reply:
            from openai_brain_adapter import send_text

            target = ("group", group_id) if group_id else ("private", user_id)
            await asyncio.to_thread(send_text, target, p_res.reply, cfg)
        return True, data

    if p_res.modified_text is not None and p_res.modified_text != p_event.text:
        updated = dict(data)
        updated["raw_message"] = p_res.modified_text
        updated["message"] = p_res.modified_text
        return False, updated

    return False, data
