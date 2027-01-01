# -*- coding: utf-8 -*-
"""Built-in MCP tool bridge plugin (`/mcp` and owner-only `/tool`)."""
from __future__ import annotations

import json

from mcp_bridge import McpToolRegistry
from plugin_api import BasePlugin, MessageEvent, PluginContext, PluginMeta, PluginResult


class BuiltinMcpPlugin(BasePlugin):
    meta = PluginMeta(
        name="builtin_mcp",
        version="1.0.0",
        description="MCP (Model Context Protocol) tool discovery (/mcp) and owner-only invocation (/tool)",
        author="XingHui",
        priority=25,
        commands=("mcp", "tool"),
    )

    def __init__(self, registry: McpToolRegistry | None = None) -> None:
        self.registry = registry

    async def on_load(self, ctx: PluginContext) -> None:
        if self.registry is None:
            self.registry = McpToolRegistry.from_config()
        if self.registry.servers:
            await self.registry.refresh()
            ctx.log(self.meta.name, f"discovered {len(self.registry.tools)} MCP tools")

    async def on_command(
        self,
        command: str,
        args: str,
        event: MessageEvent,
        ctx: PluginContext,
    ) -> PluginResult | None:
        if self.registry is None:
            self.registry = McpToolRegistry.from_config()

        if command == "mcp":
            if args.strip().lower() == "refresh" and event.is_owner:
                await self.registry.refresh()
            snap = self.registry.snapshot()
            if not snap["servers"]:
                return PluginResult(
                    handled=True,
                    reply="未配置 MCP Server。可复制 mcp_servers.example.json 为 mcp_servers.json 接入外部工具。",
                )
            lines = [f"MCP 状态：{len(snap['servers'])} 个服务 / {len(snap['tools'])} 个工具"]
            for t in snap["tools"][:15]:
                desc = f" — {t['description']}" if t["description"] else ""
                lines.append(f"- {t['qualified_name']}{desc}")
            for srv, err in snap["errors"].items():
                lines.append(f"- [离线] {srv}: {err}")
            return PluginResult(handled=True, reply="\n".join(lines))

        if command == "tool":
            if not event.is_owner:
                return PluginResult(handled=True, reply="安全限制：仅主人允许直接调用 /tool。")
            parts = args.strip().split(None, 1)
            if not parts:
                return PluginResult(handled=True, reply="用法：/tool <server__tool> [json_args]")
            tool_name = parts[0]
            raw_args = parts[1] if len(parts) > 1 else "{}"
            try:
                parsed_args = json.loads(raw_args)
                if not isinstance(parsed_args, dict):
                    raise ValueError("参数必须是 JSON 对象")
            except Exception as exc:
                return PluginResult(handled=True, reply=f"参数 JSON 解析失败：{exc}")
            try:
                result = await self.registry.call_tool(tool_name, parsed_args)
                rendered = json.dumps(result, ensure_ascii=False)
                if len(rendered) > 1200:
                    rendered = rendered[:1200] + "...(truncated)"
                return PluginResult(handled=True, reply=f"[{tool_name}] {rendered}")
            except Exception as exc:
                return PluginResult(handled=True, reply=f"工具调用失败：{type(exc).__name__}: {exc}")

        return None
