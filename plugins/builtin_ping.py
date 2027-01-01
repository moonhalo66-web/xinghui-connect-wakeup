# -*- coding: utf-8 -*-
"""Built-in diagnostics plugin (`/ping` and `/plugins`) with zero LLM token cost."""
from __future__ import annotations

from plugin_api import BasePlugin, MessageEvent, PluginContext, PluginMeta, PluginResult


class BuiltinPingPlugin(BasePlugin):
    meta = PluginMeta(
        name="builtin_ping",
        version="1.0.0",
        description="Zero-token /ping connectivity check and /plugins inventory command",
        author="XingHui",
        priority=10,
        commands=("ping", "plugins"),
    )

    async def on_command(
        self,
        command: str,
        args: str,
        event: MessageEvent,
        ctx: PluginContext,
    ) -> PluginResult | None:
        if command == "ping":
            return PluginResult(
                handled=True,
                reply=f"pong ({ctx.bot_name} | mode={ctx.mode})",
            )
        if command == "plugins":
            items = ctx.list_loaded_plugins()
            if not items:
                return PluginResult(handled=True, reply="当前未加载任何插件。")
            lines = [f"已加载插件 ({len(items)})："]
            for item in items:
                cmds = ", ".join(f"/{c}" for c in item.get("commands") or [])
                suffix = f" [{cmds}]" if cmds else ""
                lines.append(f"- {item['name']} v{item['version']}{suffix}")
            return PluginResult(handled=True, reply="\n".join(lines))
        return None
