# -*- coding: utf-8 -*-
"""Unit and integration tests for the XingHui plugin system and HTTP health endpoint."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from plugin_api import (
    PLUGIN_API_VERSION,
    BasePlugin,
    MessageEvent,
    PluginContext,
    PluginMeta,
    PluginResult,
)
from plugin_manager import PluginManager, normalize_onebot_event, parse_command, plugins_enabled
from plugins.builtin_ping import BuiltinPingPlugin
from plugins.examples.webhook_channel_example import WebhookChannelExample
import xh_config as xc
import xinghui_qq_bot


class _RewritePlugin(BasePlugin):
    meta = PluginMeta(name="rewriter", version="1.0.0", priority=10)

    async def on_message(self, event: MessageEvent, ctx: PluginContext) -> PluginResult | None:
        if event.text.startswith("raw:"):
            return PluginResult(handled=False, modified_text=event.text.replace("raw:", "clean:", 1), metadata={"rewritten": True})
        return None


class _CrashingPlugin(BasePlugin):
    meta = PluginMeta(name="crasher", version="1.0.0", priority=20, commands=("ping",))

    async def on_command(self, command: str, args: str, event: MessageEvent, ctx: PluginContext) -> PluginResult | None:
        raise RuntimeError("boom in command")

    async def on_message(self, event: MessageEvent, ctx: PluginContext) -> PluginResult | None:
        raise RuntimeError("boom in message")


class _InterceptPlugin(BasePlugin):
    meta = PluginMeta(name="interceptor", version="1.0.0", priority=30)

    async def on_message(self, event: MessageEvent, ctx: PluginContext) -> PluginResult | None:
        if "clean:stop" in event.text:
            return PluginResult(handled=True, reply="stopped by plugin", metadata={"stopped": True})
        return None


class PluginSystemTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_command_and_normalize_event(self):
        self.assertEqual(parse_command("/ping"), ("ping", ""))
        self.assertEqual(parse_command("  /Echo hello world "), ("echo", "hello world"))
        self.assertIsNone(parse_command("hello /ping"))
        self.assertIsNone(parse_command("/"))

        ev = normalize_onebot_event(
            {
                "user_id": 11111,
                "message_id": 42,
                "message": [{"type": "text", "data": {"text": "/ping"}}],
                "sender": {"nickname": "Owner"},
            },
            {"owner_qq": 11111},
        )
        self.assertEqual(ev.platform, "qq")
        self.assertEqual(ev.channel_type, "private")
        self.assertEqual(ev.route_key, "private_11111")
        self.assertTrue(ev.is_owner)
        self.assertEqual(ev.text, "/ping")

    async def test_priority_rewrite_fault_isolation_and_short_circuit(self):
        pm = PluginManager()
        pm.register(_InterceptPlugin())
        pm.register(_CrashingPlugin())
        pm.register(_RewritePlugin())
        await pm.startup_registered({"mode": "basic", "bot_name": "TestBot", "owner_qq": 11111})

        # Priority order: rewriter(10) -> crasher(20, isolated) -> interceptor(30)
        self.assertEqual([p.meta.name for p in pm.plugins], ["rewriter", "crasher", "interceptor"])

        ev = MessageEvent(
            platform="qq",
            channel_type="private",
            route_key="private_11111",
            user_id="11111",
            text="raw:stop",
            is_owner=True,
        )
        res = await pm.dispatch_event(ev)
        self.assertTrue(res.handled)
        self.assertEqual(res.reply, "stopped by plugin")
        self.assertEqual(res.modified_text, "clean:stop")
        self.assertTrue(res.metadata.get("rewritten"))
        self.assertTrue(res.metadata.get("stopped"))
        await pm.shutdown()

    async def test_command_dispatch_and_builtin_ping_discovery(self):
        plugins_dir = Path(__file__).resolve().parents[1] / "plugins"
        pm = PluginManager(plugins_dir=plugins_dir)
        loaded = await pm.load_from_directory({"mode": "basic", "bot_name": "XingHui", "owner_qq": 11111})
        self.assertIn("builtin_ping", loaded)

        ev_ping = MessageEvent(
            platform="qq",
            channel_type="private",
            route_key="private_11111",
            user_id="11111",
            text="/ping",
            is_owner=True,
        )
        res_ping = await pm.dispatch_event(ev_ping)
        self.assertTrue(res_ping.handled)
        self.assertIn("pong", res_ping.reply)

        ev_list = MessageEvent(
            platform="qq",
            channel_type="private",
            route_key="private_11111",
            user_id="11111",
            text="/plugins",
            is_owner=True,
        )
        res_list = await pm.dispatch_event(ev_list)
        self.assertTrue(res_list.handled)
        self.assertIn("builtin_ping", res_list.reply)
        await pm.shutdown()

    async def test_faulty_plugin_in_directory_does_not_break_good_plugins(self):
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td)
            (pdir / "01_broken.py").write_text("raise RuntimeError('import fail')\n", encoding="utf-8")
            (pdir / "02_good.py").write_text(
                "from plugin_api import BasePlugin, PluginMeta, PluginResult\n"
                "class GoodPlugin(BasePlugin):\n"
                "    meta = PluginMeta(name='good', version='1.0.0', commands=('hi',))\n"
                "    async def on_command(self, command, args, event, ctx):\n"
                "        return PluginResult(handled=True, reply='hi:' + args)\n",
                encoding="utf-8",
            )
            pm = PluginManager(plugins_dir=pdir)
            loaded = await pm.load_from_directory({"mode": "basic"})
            self.assertEqual(loaded, ["good"])
            ev = MessageEvent(platform="qq", channel_type="private", route_key="private_1", user_id="1", text="/hi ok")
            res = await pm.dispatch_event(ev)
            self.assertTrue(res.handled)
            self.assertEqual(res.reply, "hi:ok")
            await pm.shutdown()

    async def test_channel_plugin_example_contract(self):
        adapter = WebhookChannelExample()
        received: list[MessageEvent] = []

        async def _capture(ev: MessageEvent) -> None:
            received.append(ev)

        ctx = PluginContext(mode="basic", bot_name="XingHui")
        await adapter.start(ctx, _capture)
        await adapter.ingest_payload({"channel_id": "room1", "user_id": "u1", "text": "hello webhook"})
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0].platform, "webhook")
        self.assertEqual(received[0].text, "hello webhook")
        self.assertTrue(await adapter.send_message("room1", "reply ok"))
        self.assertEqual(adapter.sent_messages, [("room1", "reply ok")])
        await adapter.stop()

    async def test_health_endpoint_returns_ok_without_leaking_secrets(self):
        app = xinghui_qq_bot.make_app()
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/health")
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["version"], "2.0.0")
            self.assertIn("backend", body)
            self.assertIn("plugins", body)
            self.assertNotIn("owner_qq", body)
            self.assertNotIn("bot_qq", body)

    async def test_run_incoming_plugins_passes_cfg_to_send_text(self):
        from unittest.mock import patch
        import openai_brain_adapter
        import plugin_manager
        from gateway.plugins_hook import run_incoming_plugins

        pm = plugin_manager.get_plugin_manager()
        old_plugins = list(pm._plugins)
        try:
            pm._plugins = [BuiltinPingPlugin()]
            cfg = {"mode": "basic", "bot_name": "StarBot", "owner_qq": 11111, "enable_plugins": True}
            raw_ev = {"message_type": "private", "user_id": 11111, "message_id": 9, "raw_message": "/ping"}
            with patch.object(openai_brain_adapter, "send_text", return_value=True) as mock_send:
                handled, _ = await run_incoming_plugins(raw_ev, cfg, group_id=0, user_id=11111)
            self.assertTrue(handled)
            mock_send.assert_called_once()
            self.assertEqual(mock_send.call_args.args[0], ("private", 11111))
            self.assertIn("pong", mock_send.call_args.args[1])
            self.assertIs(mock_send.call_args.args[2], cfg)
        finally:
            pm._plugins = old_plugins

    def test_plugins_enabled_env_override(self):
        old = os.environ.get("XINGHUI_ENABLE_PLUGINS")
        try:
            os.environ["XINGHUI_ENABLE_PLUGINS"] = "1"
            self.assertTrue(plugins_enabled({"enable_plugins": False}))
            os.environ["XINGHUI_ENABLE_PLUGINS"] = "0"
            self.assertFalse(plugins_enabled({"enable_plugins": True}))
            os.environ.pop("XINGHUI_ENABLE_PLUGINS", None)
            self.assertTrue(plugins_enabled({"enable_plugins": True}))
            self.assertFalse(plugins_enabled({}))
            self.assertEqual(PLUGIN_API_VERSION, "1.0")
        finally:
            if old is None:
                os.environ.pop("XINGHUI_ENABLE_PLUGINS", None)
            else:
                os.environ["XINGHUI_ENABLE_PLUGINS"] = old

    def test_default_plugins_dir_falls_back_to_code_dir(self):
        from unittest.mock import patch
        import xh_config as xc

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch.object(xc, "ROOT", Path(tmp)), patch.dict(os.environ, {"XINGHUI_PLUGINS_DIR": ""}):
                pm = PluginManager()
                self.assertEqual(pm.plugins_dir, xc.CODE / "plugins")
                names = {item["name"] for item in pm.inspect_directory()}
                self.assertIn("builtin_ping", names)
                self.assertIn("builtin_mcp", names)


if __name__ == "__main__":
    unittest.main()
