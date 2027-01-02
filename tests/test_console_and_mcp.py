# -*- coding: utf-8 -*-
"""Tests for the Zero-Config Web Console, Memory V2 visual APIs, and MCP JSON-RPC bridge."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import memory_v2
import web_console
import xh_config as xc
from mcp_bridge import McpServerConfig, McpToolRegistry
from plugin_api import MessageEvent, PluginContext
from plugins.builtin_mcp import BuiltinMcpPlugin


class WebConsoleAndMcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="xinghui_console_", ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.patches = [
            patch.object(xc, "ROOT", self.root),
            patch.object(xc, "CONFIG", self.root / "active_brain.json"),
            patch.object(xc, "DATA", self.root / "data"),
            patch.object(memory_v2, "BASE_DIR", self.root),
        ]
        for p in self.patches:
            p.start()
        (self.root / "active_brain.json").write_text(
            json.dumps({"brain_backend": "deepseek", "owner_qq": 11111, "bot_qq": 22222, "bot_name": "XingHui"}),
            encoding="utf-8",
        )
        (self.root / "persona.txt").write_text("测试人设", encoding="utf-8")

    async def asyncTearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self._tmp.cleanup()

    async def test_console_ui_config_secrets_and_memory_v2_apis(self):
        app = web_console.create_console_app()
        async with TestClient(TestServer(app)) as client:
            # 1. HTML UI loads cleanly
            r_idx = await client.get("/")
            self.assertEqual(r_idx.status, 200)
            self.assertIn("XingHui Console", await r_idx.text())

            # 2. Save config & write-only secret without echoing plaintext
            r_save = await client.post(
                "/api/config",
                json={
                    "config": {"enable_plugins": True, "enable_memory": True, "enable_archive": True, "bot_name": "StarBot"},
                    "persona": "新人设",
                    "secrets": {"DEEPSEEK_API_KEY": "mock-key"},
                },
            )
            self.assertEqual(r_save.status, 200)
            save_body = await r_save.json()
            self.assertEqual(save_body["updated_secrets"], ["DEEPSEEK_API_KEY"])
            self.assertTrue(save_body["secrets_configured"]["DEEPSEEK_API_KEY"])

            r_cfg = await client.get("/api/config")
            cfg_body = await r_cfg.json()
            self.assertEqual(cfg_body["config"]["bot_name"], "StarBot")
            self.assertEqual(cfg_body["persona"], "新人设")
            self.assertNotIn("mock-key", json.dumps(cfg_body))

            # 3. Memory V2 note, forget tombstone, and inspect
            r_note = await client.post("/api/memory/note", json={"text": "偏好直接代码评审"})
            self.assertEqual(r_note.status, 200)

            r_forget = await client.post("/api/memory/forget", json={"claim": "旧偏好内容", "reason": "test"})
            self.assertEqual(r_forget.status, 200)

            r_mem = await client.get("/api/memory")
            mem_body = await r_mem.json()
            self.assertTrue(mem_body["ok"])
            self.assertEqual(len(mem_body["tombstones"]), 1)
            self.assertEqual(mem_body["tombstones"][0]["claim"], "旧偏好内容")

            # 4. Status reflects updated values
            r_st = await client.get("/api/status")
            st_body = await r_st.json()
            self.assertEqual(st_body["version"], "2.0.1")
            self.assertEqual(st_body["bot_name"], "StarBot")
            self.assertTrue(st_body["enable_memory"])
            self.assertTrue(st_body["enable_archive"])
            self.assertEqual(st_body["memory_v2"]["tombstones_count"], 1)

    async def test_console_optional_token_auth(self):
        app = web_console.create_console_app()
        with patch.dict(os.environ, {"XINGHUI_CONSOLE_TOKEN": "top-secret"}):
            async with TestClient(TestServer(app)) as client:
                self.assertEqual((await client.get("/api/status")).status, 401)
                ok_resp = await client.get("/api/status", headers={"X-Console-Token": "top-secret"})
                self.assertEqual(ok_resp.status, 200)

    async def test_console_non_loopback_requires_token_fail_closed(self):
        # Loopback without token is allowed; non-loopback without token must fail closed
        web_console.validate_bind_security("127.0.0.1", "")
        web_console.validate_bind_security("localhost", "")
        web_console.validate_bind_security("::1", "")
        with self.assertRaises(ValueError):
            web_console.validate_bind_security("0.0.0.0", "")
        with self.assertRaises(ValueError):
            web_console.validate_bind_security("192.168.1.10", "")
        web_console.validate_bind_security("0.0.0.0", "strong-token")

        with patch.dict(os.environ, {"XINGHUI_CONSOLE_TOKEN": ""}):
            self.assertEqual(web_console.main(["--host", "0.0.0.0", "--port", "8109"]), 2)
            strict_app = web_console.create_console_app(require_token=True)
            async with TestClient(TestServer(strict_app)) as client:
                resp = await client.get("/api/status")
                self.assertEqual(resp.status, 401)
                self.assertEqual((await resp.json())["error"], "console_token_required")

    async def test_mcp_http_bridge_discovery_call_and_plugin_guard(self):
        async def fake_mcp_handler(request: web.Request) -> web.Response:
            req = await request.json()
            method = req.get("method")
            rid = req.get("id")
            if method == "tools/list":
                return web.json_response(
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {
                            "tools": [
                                {
                                    "name": "echo_sum",
                                    "description": "Add two numbers",
                                    "inputSchema": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}},
                                }
                            ]
                        },
                    }
                )
            if method == "tools/call":
                args = (req.get("params") or {}).get("arguments") or {}
                return web.json_response(
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {"sum": int(args.get("a", 0)) + int(args.get("b", 0))},
                    }
                )
            return web.json_response({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "not found"}})

        mock_app = web.Application()
        mock_app.router.add_post("/mcp", fake_mcp_handler)
        async with TestServer(mock_app) as server:
            url = str(server.make_url("/mcp"))
            reg = McpToolRegistry([McpServerConfig(name="math", transport="http", url=url)])
            tools = await reg.refresh()
            self.assertEqual([t.qualified_name for t in tools], ["math__echo_sum"])
            openai_tools = reg.to_openai_tools()
            self.assertEqual(openai_tools[0]["function"]["name"], "math__echo_sum")

            res = await reg.call_tool("math__echo_sum", {"a": 19, "b": 23})
            self.assertEqual(res, {"sum": 42})

            # Plugin command checks (including owner-only guard)
            plugin = BuiltinMcpPlugin(registry=reg)
            ctx = PluginContext(mode="basic", bot_name="XingHui", owner_qq=11111)
            guest_ev = MessageEvent(platform="qq", channel_type="private", route_key="private_99", user_id="99", text="/tool math__echo_sum", is_owner=False)
            guest_res = await plugin.on_command("tool", 'math__echo_sum {"a":1,"b":2}', guest_ev, ctx)
            self.assertTrue(guest_res.handled)
            self.assertIn("仅主人", guest_res.reply)

            owner_ev = MessageEvent(platform="qq", channel_type="private", route_key="private_11111", user_id="11111", text="/tool math__echo_sum", is_owner=True)
            owner_res = await plugin.on_command("tool", 'math__echo_sum {"a":7,"b":8}', owner_ev, ctx)
            self.assertTrue(owner_res.handled)
            self.assertIn("15", owner_res.reply)

            # Automatic OpenAI-compatible MCP function-calling loop
            from mcp_bridge import run_openai_tool_loop

            turn = {"n": 0}

            async def fake_llm(convo, tools):
                turn["n"] += 1
                if turn["n"] == 1:
                    self.assertTrue(any(t["function"]["name"] == "math__echo_sum" for t in tools))
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "math__echo_sum", "arguments": '{"a": 10, "b": 32}'},
                            }
                        ],
                    }
                tool_msgs = [m for m in convo if m.get("role") == "tool"]
                self.assertEqual(len(tool_msgs), 1)
                self.assertIn("42", tool_msgs[0]["content"])
                return {"role": "assistant", "content": "答案是 42"}

            final_text, trace = await run_openai_tool_loop(fake_llm, [{"role": "user", "content": "10+32?"}], reg)
            self.assertEqual(final_text, "答案是 42")
            self.assertEqual(len(trace), 1)
            self.assertTrue(trace[0]["ok"])

    async def test_memory_v2_hybrid_recall_and_tombstones(self):
        memory_v2.atomic_write_summary("# Profile\n- 偏好简洁硬核回复\n- 旧规则：回复结尾加波浪号\n")
        memory_v2.forget_memory("旧规则：回复结尾加波浪号", reason="test", archive_l0=False)
        archive = [
            {"text": "硬件笔记：IMU采样频率设置为200Hz并使用互补滤波"},
            {"text": "旧规则：回复结尾加波浪号"},
        ]
        res = memory_v2.hybrid_recall("IMU 采样频率", archive_messages=archive, limit=3)
        self.assertIn("偏好简洁硬核回复", res["combined_context"])
        self.assertIn("200Hz", res["combined_context"])
        self.assertNotIn("波浪号", res["combined_context"])

    async def test_bugfix_guards_invalid_port_and_reentrant_loop(self):
        import openai_brain_adapter as oba

        async def _double(x: int) -> int:
            return x * 2

        # Called inside a running event loop -> must not raise RuntimeError
        self.assertEqual(oba._run_coro_sync(_double(21)), 42)

        app = web_console.create_console_app()
        async with TestClient(TestServer(app)) as client:
            bad_port = await client.post("/api/config", json={"config": {"qq_webhook_port": 99999}})
            self.assertEqual(bad_port.status, 400)
            bad_int = await client.post("/api/config", json={"config": {"owner_qq": "not-a-number"}})
            self.assertEqual(bad_int.status, 400)
            bad_bool = await client.post("/api/config", json={"config": {"owner_qq": True}})
            self.assertEqual(bad_bool.status, 400)
            bad_backend = await client.post("/api/config", json={"config": {"brain_backend": "invalid-provider"}})
            self.assertEqual(bad_backend.status, 400)
            bad_json = await client.post("/api/config", data="{broken", headers={"Content-Type": "application/json"})
            self.assertEqual(bad_json.status, 400)
            bad_arr = await client.post("/api/memory/note", json=["not-a-dict"])
            self.assertEqual(bad_arr.status, 400)
            bad_env = await client.post("/api/config", json={"secrets": {"OPENAI_API_KEY": "abc\nINJECTED=1"}})
            self.assertEqual(bad_env.status, 400)
            csrf_blocked = await client.post(
                "/api/memory/note",
                json={"text": "evil"},
                headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"},
            )
            self.assertEqual(csrf_blocked.status, 403)
            short_forget = await client.post("/api/memory/forget", json={"claim": "a"})
            self.assertEqual(short_forget.status, 400)
            self.assertFalse((await short_forget.json())["ok"])

    async def test_memory_v2_prefix_notes_and_vault_isolation(self):
        prefix = "这是一个超过二十四个字的共同前缀用于验证不会被截断误吞"
        r1 = memory_v2.record_ad_hoc_note(prefix + "：旧版本使用 Flask", section="preferences", also_sync_l0=False)
        self.assertTrue(r1["ok"])
        r2 = memory_v2.record_ad_hoc_note(prefix + "：新版本改为 FastAPI", section="preferences", also_sync_l0=False)
        self.assertTrue(r2["ok"])
        summary = memory_v2.load_summary_text()
        self.assertIn("FastAPI", summary)

        # Non-owner vault must never read or backfill owner's private chat archive
        cap = memory_v2.maybe_capture_recent_owner_chat(force=True, vault_id="guest_demo")
        self.assertTrue(cap.get("skipped"))
        self.assertEqual(cap.get("reason"), "non-owner-vault-isolated")
        bf = memory_v2.backfill_recent_rollouts(days=7, vault_id="guest_demo")
        self.assertFalse(bf.get("ok"))
        self.assertEqual(bf.get("reason"), "route-key-required-for-vault")


if __name__ == "__main__":
    unittest.main()
