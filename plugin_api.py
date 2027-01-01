# -*- coding: utf-8 -*-
"""Public plugin contract for XingHui gateway extensions.

Plugins can extend the gateway in three clean ways without modifying core files:
1. Command plugins: handle `/command args` triggers with zero LLM token cost.
2. Message hook plugins: inspect, enrich, or short-circuit incoming messages.
3. Channel plugins: adapt external chat platforms (Telegram, Discord, Webhook, etc.)
   into the unified `MessageEvent` model.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PLUGIN_API_VERSION = "1.0"


@dataclass(frozen=True)
class PluginMeta:
    """Declarative metadata for a plugin."""

    name: str
    version: str = "0.1.0"
    description: str = ""
    author: str = ""
    api_version: str = PLUGIN_API_VERSION
    priority: int = 100
    commands: tuple[str, ...] = ()


@dataclass
class MessageEvent:
    """Normalized incoming message event passed through the plugin pipeline."""

    platform: str
    channel_type: str  # "private" | "group" | custom
    route_key: str
    user_id: str
    text: str
    group_id: str = ""
    sender_name: str = ""
    message_id: str = ""
    is_owner: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class PluginResult:
    """Outcome returned by a plugin hook or command handler.

    - Set `handled=True` to short-circuit downstream plugins and LLM dispatch.
    - Set `reply` to send a direct text reply back to the originating conversation.
    - Set `modified_text` (with `handled=False`) to rewrite/enrich text before
      forwarding to subsequent plugins and the model backend.
    """

    handled: bool = False
    reply: str = ""
    modified_text: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class PluginContext:
    """Safe, secret-free runtime context exposed to plugins."""

    def __init__(
        self,
        *,
        mode: str = "basic",
        bot_name: str = "助手",
        owner_qq: int = 0,
        data_dir: Path | None = None,
        loaded_plugins_provider: Any = None,
    ) -> None:
        self.mode = mode
        self.bot_name = bot_name
        self.owner_qq = owner_qq
        self._data_dir = Path(data_dir) if data_dir is not None else Path("data")
        self._loaded_plugins_provider = loaded_plugins_provider

    def plugin_data_dir(self, plugin_name: str) -> Path:
        """Return an isolated writable directory for a plugin's own state."""
        safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in plugin_name)
        target = self._data_dir / "plugins" / (safe or "unnamed")
        target.mkdir(parents=True, exist_ok=True)
        return target

    def list_loaded_plugins(self) -> list[dict[str, Any]]:
        """Return metadata snapshots for all currently loaded plugins."""
        if callable(self._loaded_plugins_provider):
            return list(self._loaded_plugins_provider())
        return []

    def log(self, plugin_name: str, message: str) -> None:
        print(f"[plugin:{plugin_name}] {message}", flush=True)


class BasePlugin(ABC):
    """Base class for all XingHui command and message hook plugins."""

    meta: PluginMeta

    async def on_load(self, ctx: PluginContext) -> None:
        """Called once when the plugin is registered and activated."""

    async def on_unload(self) -> None:
        """Called when the gateway shuts down or unloads the plugin."""

    async def on_command(
        self,
        command: str,
        args: str,
        event: MessageEvent,
        ctx: PluginContext,
    ) -> PluginResult | None:
        """Handle a `/command args` invocation if `command` is declared in `meta.commands`."""
        return None

    async def on_message(
        self,
        event: MessageEvent,
        ctx: PluginContext,
    ) -> PluginResult | None:
        """Inspect, transform, or short-circuit a normalized incoming message."""
        return None


class ChannelPlugin(BasePlugin, ABC):
    """Abstract adapter contract for connecting a new messaging platform."""

    platform_name: str = "custom"

    @abstractmethod
    async def start(self, ctx: PluginContext, on_event: Any) -> None:
        """Start receiving events from the external platform and invoke `on_event(MessageEvent)`."""

    @abstractmethod
    async def stop(self) -> None:
        """Gracefully stop listeners and close external connections."""

    @abstractmethod
    async def send_message(self, target: str, text: str, **kwargs: Any) -> bool:
        """Send an outbound text message to a platform-specific target identifier."""
