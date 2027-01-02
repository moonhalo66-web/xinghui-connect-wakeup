# -*- coding: utf-8 -*-
"""XingHui v2.0 QQ OneBot v11 Async Gateway.

Receives OneBot v11 HTTP webhook events, enforces HMAC signatures & allowlists,
runs isolated plugins, archives redacted messages into SQLite FTS5, revokes
recalled messages from both the durable queue and archive, and dispatches
replies through the configured model backend.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys

from aiohttp import web

import chat_archive
import gateway_queue
import memory_v2
import xh_config as xc
from gateway import (
    create_gateway_app,
    handle_health,
    init_plugins,
    is_event_authorized,
    parse_onebot_payload,
    resolve_bind_host,
    run_incoming_plugins,
    shutdown_plugins,
    verify_onebot_signature,
)
from shared_memory import original_text
from task_guard import is_message_recalled, mark_message_recalled


def _archive_incoming(route_key: str, data: dict, msg_id: int) -> None:
    text = original_text(data)
    if not text:
        return
    sender = data.get("sender") if isinstance(data.get("sender"), dict) else {}
    sender_name = str(sender.get("card") or sender.get("nickname") or data.get("user_id") or "")
    redacted = memory_v2.redact_secrets(text)
    chat_archive.archive_message(
        route_key=route_key,
        sender_name=sender_name,
        content=redacted,
        role="user",
        sender_id=str(data.get("user_id") or ""),
        msg_id=str(msg_id or ""),
    )


def _revoke_recalled(msg_id: int, route_key: str) -> None:
    try:
        memory_v2.revoke_message_by_id(msg_id, route_key=route_key, source="qq_recall")
    except Exception:
        pass


async def handle_onebot_event(request: web.Request) -> web.Response:
    secret = os.getenv("ONEBOT_WEBHOOK_SECRET", "")
    if secret:
        raw_body = await request.read()
        if not verify_onebot_signature(raw_body, request.headers.get("X-Signature", ""), secret):
            raise web.HTTPUnauthorized()

    cfg = xc.config(required=False)
    try:
        parsed = parse_onebot_payload(await request.json(), cfg)
    except (KeyError, TypeError, ValueError):
        raise web.HTTPBadRequest() from None
    if parsed is None:
        return web.json_response({})
    if not is_event_authorized(parsed, cfg):
        return web.json_response({})

    data = parsed.data
    uid, gid, bot_qq, post_type = parsed.user_id, parsed.group_id, parsed.bot_qq, parsed.post_type
    route_key = f"group_{gid}" if gid else f"private_{uid}"

    if post_type == "notice" and data.get("notice_type") in ("friend_recall", "group_recall"):
        rec_mid = parsed.message_id
        if rec_mid:
            mark_message_recalled(rec_mid)
            asyncio.create_task(asyncio.to_thread(_revoke_recalled, rec_mid, route_key))
        return web.json_response({})

    if post_type == "message":
        if uid == bot_qq or is_message_recalled(parsed.message_id):
            return web.json_response({})
        handled, data = await run_incoming_plugins(data, cfg, group_id=gid, user_id=uid)
        if handled:
            return web.json_response({})
        if cfg.get("enable_archive"):
            asyncio.create_task(asyncio.to_thread(_archive_incoming, route_key, data, parsed.message_id))
        await gateway_queue.accept(data, cfg)

    return web.json_response({})


def make_app() -> web.Application:
    return create_gateway_app(
        onebot_handler=handle_onebot_event,
        health_handler=handle_health,
    )


async def run_gateway() -> None:
    cfg = xc.config(required=True)
    xc.validate(cfg)
    host = resolve_bind_host(cfg)
    port = int(os.getenv("QQ_WEBHOOK_PORT") or cfg.get("qq_webhook_port") or 8080)

    await init_plugins(cfg)
    app = make_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()

    worker_task = asyncio.create_task(gateway_queue.worker())
    print(
        f"[XingHui v2.0] OneBot v11 Gateway -> http://{host}:{port}/ "
        f"(health: http://{host}:{port}/health | backend={xc.backend(cfg)})",
        flush=True,
    )
    try:
        await asyncio.Event().wait()
    finally:
        worker_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker_task
        await shutdown_plugins()
        await runner.cleanup()


def main() -> int:
    try:
        asyncio.run(run_gateway())
    except KeyboardInterrupt:
        return 0
    except ValueError as exc:
        print(f"[XingHui] 配置错误：{exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
