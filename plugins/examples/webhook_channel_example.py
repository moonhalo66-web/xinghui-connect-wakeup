# -*- coding: utf-8 -*-
"""Example ChannelPlugin showing how to adapt a generic HTTP Webhook platform."""
from __future__ import annotations

from typing import Any

from plugin_api import ChannelPlugin, MessageEvent, PluginContext, PluginMeta


class WebhookChannelExample(ChannelPlugin):
    """Minimal reference adapter demonstrating the `ChannelPlugin` interface.

    Copy this file into `plugins/` (out of `plugins/examples/`) and implement
    real transport calls to integrate Telegram, Discord, Feishu, Slack, or any
    custom webhook channel.
    """

    platform_name = "webhook"
    meta = PluginMeta(
        name="webhook_channel_example",
        version="0.1.0",
        description="Reference ChannelPlugin adapter for external HTTP webhook platforms",
        author="XingHui",
        priority=50,
    )

    def __init__(self) -> None:
        self._running = False
        self._on_event: Any = None
        self.sent_messages: list[tuple[str, str]] = []

    async def start(self, ctx: PluginContext, on_event: Any) -> None:
        self._running = True
        self._on_event = on_event
        ctx.log(self.meta.name, "webhook channel adapter started")

    async def stop(self) -> None:
        self._running = False
        self._on_event = None

    async def ingest_payload(self, payload: dict[str, Any]) -> None:
        """Convert an inbound webhook dict into a normalized `MessageEvent`."""
        if not self._running or not callable(self._on_event):
            return
        event = MessageEvent(
            platform=self.platform_name,
            channel_type=str(payload.get("channel_type") or "private"),
            route_key=f"webhook_{payload.get('channel_id', 'default')}",
            user_id=str(payload.get("user_id") or "anonymous"),
            sender_name=str(payload.get("sender_name") or "User"),
            text=str(payload.get("text") or "").strip(),
            message_id=str(payload.get("message_id") or ""),
            raw=dict(payload),
        )
        await self._on_event(event)

    async def send_message(self, target: str, text: str, **kwargs: Any) -> bool:
        if not text:
            return False
        self.sent_messages.append((target, text))
        return True
