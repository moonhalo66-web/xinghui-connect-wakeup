# -*- coding: utf-8 -*-
"""Model Context Protocol (MCP) JSON-RPC 2.0 tool bridge for XingHui.

Supports both HTTP JSON-RPC endpoints and local stdio MCP servers configured via
`mcp_servers.json` (or `XINGHUI_MCP_CONFIG`). Provides tool discovery (`tools/list`),
isolated execution (`tools/call`), and OpenAI-compatible tool schema export.
"""
from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import ClientSession, ClientTimeout

import xh_config as xc

MCP_PROTOCOL_VERSION = "2024-11-05"


@dataclass(frozen=True)
class McpServerConfig:
    """Declarative configuration for one MCP server."""

    name: str
    transport: str = "http"  # "http" | "stdio"
    url: str = ""
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    timeout_sec: float = 15.0


@dataclass(frozen=True)
class McpToolSpec:
    """Normalized MCP tool descriptor."""

    server: str
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=lambda: {"type": "object", "properties": {}})

    @property
    def qualified_name(self) -> str:
        return f"{self.server}__{self.name}"

    def to_openai_tool(self) -> dict[str, Any]:
        """Export tool metadata in OpenAI / DeepSeek function-calling schema format."""
        return {
            "type": "function",
            "function": {
                "name": self.qualified_name,
                "description": self.description or f"MCP tool {self.name} from {self.server}",
                "parameters": self.input_schema or {"type": "object", "properties": {}},
            },
        }


def mcp_config_path() -> Path:
    env_path = os.getenv("XINGHUI_MCP_CONFIG", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    return xc.ROOT / "mcp_servers.json"


def load_mcp_server_configs(path: Path | None = None) -> list[McpServerConfig]:
    """Load enabled MCP server definitions from JSON config file."""
    cfg_path = path or mcp_config_path()
    if not cfg_path.is_file():
        return []
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    servers_obj = raw.get("mcpServers") if isinstance(raw, dict) else None
    if not isinstance(servers_obj, dict):
        return []

    items: list[McpServerConfig] = []
    for name, entry in servers_obj.items():
        if not isinstance(entry, dict) or not entry.get("enabled", True):
            continue
        transport = str(entry.get("transport") or ("stdio" if entry.get("command") else "http")).strip().lower()
        cmd_raw = entry.get("command")
        if isinstance(cmd_raw, str):
            cmd = [cmd_raw] + [str(a) for a in (entry.get("args") or [])]
        elif isinstance(cmd_raw, list):
            cmd = [str(a) for a in cmd_raw]
        else:
            cmd = []
        items.append(
            McpServerConfig(
                name=str(name).strip(),
                transport=transport,
                url=str(entry.get("url") or "").strip(),
                command=cmd,
                env={str(k): str(v) for k, v in (entry.get("env") or {}).items()} if isinstance(entry.get("env"), dict) else {},
                headers={str(k): str(v) for k, v in (entry.get("headers") or {}).items()} if isinstance(entry.get("headers"), dict) else {},
                enabled=bool(entry.get("enabled", True)),
                timeout_sec=float(entry.get("timeout_sec") or 15.0),
            )
        )
    return items


class McpClient:
    """Minimal async JSON-RPC 2.0 client supporting HTTP and stdio MCP transports."""

    def __init__(self, server: McpServerConfig) -> None:
        self.server = server
        self._req_id = 0

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    async def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
            "params": params or {},
        }
        if self.server.transport == "http":
            return await self._request_http(payload)
        if self.server.transport == "stdio":
            return await self._request_stdio(payload)
        raise ValueError(f"Unsupported MCP transport: {self.server.transport!r}")

    async def _request_http(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.server.url:
            raise ValueError(f"MCP server {self.server.name!r} is missing url")
        headers = {"Content-Type": "application/json", **self.server.headers}
        timeout = ClientTimeout(total=self.server.timeout_sec)
        async with ClientSession(trust_env=False, timeout=timeout) as session:
            async with session.post(self.server.url, json=payload, headers=headers) as resp:
                resp.raise_for_status()
                body = await resp.json()
        if isinstance(body, dict) and "error" in body and body["error"]:
            raise RuntimeError(f"MCP error: {body['error']}")
        return body.get("result", {}) if isinstance(body, dict) else {}

    async def _request_stdio(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.server.command:
            raise ValueError(f"MCP stdio server {self.server.name!r} is missing command")
        env = dict(os.environ)
        env.update(self.server.env)
        proc = await asyncio.create_subprocess_exec(
            *self.server.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            limit=4 * 1024 * 1024,
        )
        try:
            init_msg = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 0,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "xinghui-mcp-bridge", "version": "1.0.0"},
                    },
                }
            )
            initialized_notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
            req_msg = json.dumps(payload)
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write((init_msg + "\n" + initialized_notif + "\n" + req_msg + "\n").encode("utf-8"))
            await proc.stdin.drain()

            target_id = payload["id"]
            deadline = asyncio.get_running_loop().time() + self.server.timeout_sec
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError(f"MCP stdio server {self.server.name!r} timed out")
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
                if not line:
                    break
                try:
                    msg = json.loads(line.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == target_id:
                    if msg.get("error"):
                        raise RuntimeError(f"MCP error: {msg['error']}")
                    return msg.get("result", {})
            raise RuntimeError(f"MCP stdio server {self.server.name!r} closed without response")
        finally:
            if proc.stdin is not None and not proc.stdin.is_closing():
                try:
                    proc.stdin.close()
                except Exception:
                    pass
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def list_tools(self) -> list[McpToolSpec]:
        result = await self.request("tools/list", {})
        raw_tools = result.get("tools") if isinstance(result, dict) else []
        specs: list[McpToolSpec] = []
        if isinstance(raw_tools, list):
            for item in raw_tools:
                if not isinstance(item, dict) or not item.get("name"):
                    continue
                specs.append(
                    McpToolSpec(
                        server=self.server.name,
                        name=str(item["name"]),
                        description=str(item.get("description") or ""),
                        input_schema=item.get("inputSchema") if isinstance(item.get("inputSchema"), dict) else {"type": "object", "properties": {}},
                    )
                )
        return specs

    async def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self.request("tools/call", {"name": tool_name, "arguments": arguments or {}})


class McpToolRegistry:
    """Discovers, caches, and executes tools across multiple configured MCP servers."""

    def __init__(self, servers: list[McpServerConfig] | None = None) -> None:
        self._servers: dict[str, McpServerConfig] = {s.name: s for s in (servers or [])}
        self._tools: dict[str, McpToolSpec] = {}
        self._errors: dict[str, str] = {}

    @classmethod
    def from_config(cls, path: Path | None = None) -> "McpToolRegistry":
        return cls(load_mcp_server_configs(path))

    @property
    def servers(self) -> list[McpServerConfig]:
        return list(self._servers.values())

    @property
    def tools(self) -> list[McpToolSpec]:
        return list(self._tools.values())

    @property
    def errors(self) -> dict[str, str]:
        return dict(self._errors)

    def register_server(self, server: McpServerConfig) -> None:
        self._servers[server.name] = server

    async def refresh(self) -> list[McpToolSpec]:
        self._tools.clear()
        self._errors.clear()
        for server in self._servers.values():
            if not server.enabled:
                continue
            client = McpClient(server)
            try:
                discovered = await client.list_tools()
                for spec in discovered:
                    self._tools[spec.qualified_name] = spec
            except Exception as exc:
                self._errors[server.name] = f"{type(exc).__name__}: {exc}"
        return self.tools

    def to_openai_tools(self) -> list[dict[str, Any]]:
        return [spec.to_openai_tool() for spec in self._tools.values()]

    async def call_tool(self, qualified_or_short_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        spec = self._tools.get(qualified_or_short_name)
        if spec is None:
            matches = [t for t in self._tools.values() if t.name == qualified_or_short_name]
            if len(matches) == 1:
                spec = matches[0]
            elif len(matches) > 1:
                raise ValueError(f"Ambiguous tool name {qualified_or_short_name!r}; use server__tool format")
            else:
                raise KeyError(f"Unknown MCP tool: {qualified_or_short_name!r}")
        server = self._servers[spec.server]
        client = McpClient(server)
        return await client.call_tool(spec.name, arguments or {})

    def snapshot(self) -> dict[str, Any]:
        return {
            "servers": [
                {"name": s.name, "transport": s.transport, "enabled": s.enabled}
                for s in self._servers.values()
            ],
            "tools": [
                {
                    "qualified_name": t.qualified_name,
                    "server": t.server,
                    "name": t.name,
                    "description": t.description,
                }
                for t in self._tools.values()
            ],
            "errors": dict(self._errors),
        }


async def run_openai_tool_loop(
    call_llm: Any,
    messages: list[dict[str, Any]],
    registry: McpToolRegistry,
    *,
    max_rounds: int = 4,
) -> tuple[str, list[dict[str, Any]]]:
    """Execute an OpenAI-compatible automatic MCP function-calling loop.

    `call_llm(messages, tools)` should return a raw OpenAI-style choice message dict
    (`{"role": "assistant", "content": "...", "tool_calls": [...]}`).
    Returns `(final_text, executed_tool_trace)`.
    """
    convo = list(messages)
    tools = registry.to_openai_tools()
    trace: list[dict[str, Any]] = []

    for _ in range(max(1, max_rounds)):
        assistant_msg = await call_llm(convo, tools)
        tool_calls = assistant_msg.get("tool_calls") or []
        if not tool_calls:
            content = str(assistant_msg.get("content") or "").strip()
            return content, trace

        convo.append(assistant_msg)
        for tc in tool_calls:
            tc_id = str(tc.get("id") or "call_0")
            fn = tc.get("function") or {}
            fn_name = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                parsed_args = dict(parsed) if isinstance(parsed, dict) else {}
            except Exception:
                parsed_args = {}
            try:
                result = await registry.call_tool(fn_name, parsed_args)
                output = json.dumps(result, ensure_ascii=False)
                trace.append({"tool": fn_name, "ok": True, "result": result})
            except Exception as exc:
                output = json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)
                trace.append({"tool": fn_name, "ok": False, "error": str(exc)})
            convo.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": output})

    # Final synthesis turn without further tool calls
    final_msg = await call_llm(convo, [])
    return str(final_msg.get("content") or "").strip(), trace
