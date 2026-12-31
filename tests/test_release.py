"""First-run checks. No live QQ, login, browser, credentials or model service."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from PIL import Image
from dotenv import dotenv_values

import bilibili_manager as bili
import chat_archive
import checkpoint_guard
import harness_bridge
import memory_engine
import openai_brain_adapter as api
import setup_assistant as wizard
import speak
import xh_config as xc


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="fresh 用户 ")
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.cfg = dict(owner_qq=78111, bot_qq=78222, mode="basic", brain_backend="ollama",
                        allowed_groups=[78333], onebot_api="http://127.0.0.1:3000")
        self.apply(patch.multiple(xc, CONFIG=root / "active_brain.json", ROOT=root, DATA=root / "data"))
        self.apply(patch.object(chat_archive, "ARCHIVE_DB_PATH", str(xc.DATA / "chat_archive.db")))
        self.apply(patch.object(memory_engine, "is_message_recalled", side_effect=lambda mid: mid == 27))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(
            ("XINGHUI_", "SELF_MEMORY_", "ONEBOT_", "DEEPSEEK_", "OPENAI_", "BRAIN_", "DSH_", "OLLAMA_"))}
        self.env.update(XINGHUI_BASE_DIR=str(root), PYTHONUTF8="1", OLLAMA_MODEL="offline")
        self.apply(patch.dict(os.environ, self.env, clear=True))
        self.configure()

    def apply(self, scope):
        result = scope.start()
        self.addCleanup(scope.stop)
        return result

    def configure(self, **kwargs):
        self.cfg.update(kwargs)
        xc.CONFIG.write_text(json.dumps(self.cfg), encoding="utf-8")

    def cli(self, *args):
        return subprocess.run([sys.executable, *args], cwd=xc.CODE, capture_output=True,
                              env=self.env, timeout=25, encoding="utf-8", errors="replace")

    def seed(self):
        from datetime import datetime
        stamp = datetime(2025, 1, 1, 12).timestamp()
        for mid, route, sender, role, line in [
            (21, "private_78111", "78111", "user", "我决定优先学习数学"),
            (22, "private_78111", "78111", "user", "明天计划去图书馆"),
            (23, "private_78111", "78111", "user", "记住密码：不能写"),
            (24, "private_78111", "78111", "assistant", "我决定替你去"),
            (25, "group_78333", "78111", "user", "明天群聊"),
            (26, "private_78111", "78112", "user", "我喜欢假消息"),
            (27, "private_78111", "78111", "user", "这条决定已撤回")]:
            self.assertTrue(chat_archive.archive_message(route, "tester", line, role=role,
                            sender_id=sender, msg_id=str(mid), ts=stamp))

    def test_empty_diary_cli_and_error_status(self):
        args = ("diary_writer.py", "consolidate", "--date", "2025-01-01")
        res = self.cli(*args)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('"status": "empty"', res.stdout)
        self.seed()
        self.configure(enable_diary_sync=True, enable_memory=False)
        res = self.cli(*args)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn('"ok": false', res.stdout)

    def test_diary_only_owner_and_repeatable(self):
        self.seed()
        with patch.object(memory_engine.bridge, "request") as post:
            for _ in range(2):
                report = memory_engine.distill_day("2025-01-01", push_to_self_memory=True)
                self.assertEqual(report["decisions"], ["我决定优先学习数学"])
                self.assertEqual(report["open_loops"], ["明天计划去图书馆"])
            post.assert_not_called()
        from contextlib import closing
        with closing(sqlite3.connect(chat_archive.ARCHIVE_DB_PATH)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM l1_index WHERE kind='dream_digest'").fetchone()[0], 1)

    def test_diary_sync_receipt_and_retry(self):
        self.seed()
        self.configure(enable_diary_sync=True, enable_memory=True)
        with patch.object(memory_engine.bridge, "request", side_effect=[{"ingested": False}, {"ingested": True}]) as post:
            with self.assertRaises(RuntimeError):
                memory_engine.distill_day("2025-01-01", True)
            self.assertEqual(memory_engine.distill_day("2025-01-01", True)["sync"]["added"], 1)
            self.assertEqual(memory_engine.distill_day("2025-01-01", True)["sync"]["added"], 0)
            self.assertEqual(post.call_count, 2)
            self.assertEqual(post.call_args.args[1]["scope"], "project:qq/78222/private_78111")
            self.assertNotIn("密码", post.call_args.args[1]["body"])

    def test_broken_images_never_reach_onebot(self):
        f = self.root / "broken.png"
        with patch.object(speak, "_post_json") as send:
            for content in (None, b"", b"not a png" * 80):
                if content is not None:
                    f.write_bytes(content)
                self.assertFalse(speak._send_single_qq_msg("test", "private", 78111, "", image_path=str(f)))
                self.assertFalse(speak._send_single_qq_msg("test", "private", 78111, f"图片[图片:{f}]"))
            with patch.object(checkpoint_guard, "verify_image_artifact", side_effect=OSError):
                self.assertFalse(speak._send_single_qq_msg("test", "private", 78111, "", image_path=str(f)))
            send.assert_not_called()

    def test_real_png_and_truncated_png(self):
        f = self.root / "图片.png"
        Image.new("RGB", (8, 8), "red").save(f)
        self.assertTrue(checkpoint_guard.verify_image_artifact(f)[0])
        with patch.object(speak, "_post_json", return_value={"status":"ok","retcode":0,"data":{"message_id":1}}) as post:
            self.assertTrue(speak._send_single_qq_msg("test", "private", 78111, "", image_path=str(f)))
            post.assert_called_once()
        f.write_bytes(f.read_bytes()[:35])
        self.assertFalse(checkpoint_guard.verify_image_artifact(f)[0])

    def test_wizard_preserves_secrets_and_user_files(self):
        self.configure(owner_qq=0, bot_qq=0, brain_backend="deepseek")
        env = self.root / ".env"
        persona = self.root / "persona.txt"
        env.write_text("# keep\nDEEPSEEK_API_KEY=\n", encoding="utf-8")
        persona.write_text("小兔子", encoding="utf-8")
        with patch.object(sys.stdin,"isatty",return_value=True), \
             patch("builtins.input",side_effect=["78111","78222","deepseek"]), \
             patch.object(wizard.getpass,"getpass",side_effect=["test-only","",""]):
            wizard.configure()
            before = env.read_bytes(), xc.CONFIG.read_bytes()
            wizard.configure()
        self.assertEqual(before, (env.read_bytes(), xc.CONFIG.read_bytes()))
        self.assertEqual(dotenv_values(env)["DEEPSEEK_API_KEY"], "test-only")
        self.assertTrue(env.read_text(encoding="utf8").startswith("# keep"))
        self.assertNotIn("test-only", xc.CONFIG.read_text())
        self.assertEqual(persona.read_text(encoding="utf8"), "小兔子")

    def test_doctor_checks_login_without_sending(self):
        client = MagicMock()
        resp = client.post.return_value
        resp.status_code = 200
        resp.json.side_effect = [{"retcode":0,"data":{"user_id":78222}}, {"retcode":0,"data":{"online":True}}]
        wizard.onebot(client, self.cfg)
        self.assertEqual([c.args[0].split("/")[-1] for c in client.post.call_args_list], ["get_login_info","get_status"])
        resp.json.side_effect = None
        resp.json.return_value = {"retcode":0,"data":{"user_id":11111}}
        with self.assertRaisesRegex(ValueError, "bot_qq"):
            wizard.onebot(client, self.cfg)
        resp.status_code = 401
        with self.assertRaisesRegex(ValueError, "ACCESS_TOKEN"):
            wizard.onebot(client, self.cfg)
        client.get.return_value.status_code = 200
        client.get.return_value.json.return_value = {"data":[{"id":"offline"}]}
        self.assertIn("未调用", wizard.models(client, self.cfg))

    def test_bili_mismatch_stops_login(self):
        self.configure(enable_bilibili=True, bot_bilibili_id="55555", owner_bilibili_id="66666")
        xc.validate_bilibili(self.cfg)
        with patch.object(bili, "apply_cookies_to_session", return_value=True), \
             patch.object(bili, "log"), patch.dict(bili.shared_state), patch.object(bili.http_session, "get") as get:
            get.return_value.json.return_value = dict(code=0, data=dict(isLogin=True, mid=77777))
            self.assertFalse(bili.verify_login())
            self.assertFalse(bili.shared_state["logged_in"])
            get.return_value.json.return_value = dict(code=0, data=dict(isLogin=True, mid=55555))
            self.assertTrue(bili.verify_login())

    def test_optional_config_not_silent(self):
        for invalid in [dict(enable_bilibili=True), dict(enable_douyin=True),
                        dict(enable_diary_sync=True), dict(enable_bilibili=True,
                             owner_bilibili_id="12345",bot_bilibili_id="12345")]:
            with self.assertRaises(ValueError):
                wizard.optional_checks(dict(self.cfg, **invalid))

    def test_harness_owner_reply_and_group_denial(self):
        self.configure(brain_backend="harness")
        with patch.object(harness_bridge, "validate_install"), patch.dict(os.environ, DEEPSEEK_API_KEY="mock"), \
                patch.object(harness_bridge, "run", return_value="收到") as run, patch.object(api,"send_text",return_value=True) as send:
            with self.assertRaises(ValueError):
                api.deliver("hi", "group_78333")
            run.assert_not_called()
            self.assertEqual(api.deliver("hi", "private_78111"), (True, "sent"))
            self.assertEqual(send.call_args.args[:2], (("private", 78111), "收到"))

            send.reset_mock()
            def change_owner(*args):
                self.configure(owner_qq=78112, allowed_private=[78111])
                return "不应发送"
            run.side_effect = change_owner
            self.assertEqual(api.deliver("hi", "private_78111"), (False, "cancelled"))
            send.assert_not_called()

    def test_bili_interactive_login_uses_ephemeral_window(self):
        fake = MagicMock()
        factory = fake.sync_playwright.return_value.__enter__.return_value.chromium
        browser = factory.launch.return_value
        context = browser.new_context.return_value
        context.cookies.return_value = [
            dict(name="SESSDATA", value="fixture", domain=".bilibili.com"),
            dict(name="bili_jct", value="fixture", domain=".bilibili.com"),
            dict(name="SESSDATA", value="ignored", domain=".example.org"),
            dict(name="unrelated", value="ignored", domain=".bilibili.com")]
        with patch.dict(sys.modules, {"playwright.sync_api": fake}), \
             patch.object(bili, "_interactive_session", None), patch("builtins.input", return_value=""), \
             patch.object(bili, "verify_login", return_value=True):
            self.assertTrue(bili.interactive_login())
            factory.launch.assert_called_once_with(channel="msedge", headless=False)
            browser.new_context.assert_called_once_with()
            self.assertEqual(bili.load_cookies(), dict(SESSDATA="fixture", bili_jct="fixture"))
            browser.close.assert_called_once()
            self.assertEqual(context.new_page.return_value.goto.call_args.args[0], "https://www.bilibili.com/")

    def test_doctor_cli_only_requests_status_and_models(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import socket
        import threading
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, payload):
                seen.append((self.command, self.path))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def do_POST(self):
                data = {"user_id":78222} if self.path == "/get_login_info" else {"online":True}
                self.respond({"retcode":0, "data":data})

            def do_GET(self):
                self.respond({"data":[{"id":"offline"}]})

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            with socket.socket() as spare:
                spare.bind(("127.0.0.1", 0))
                self.configure(qq_webhook_port=spare.getsockname()[1], onebot_api=base)
            self.env["OLLAMA_BASE_URL"] = base + "/v1"
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                result = self.cli("setup_local.py", "doctor")
                self.assertEqual(result.returncode, 0, result.stderr)
            finally:
                server.shutdown()
        self.assertEqual(seen, [("POST", "/get_login_info"), ("POST", "/get_status"), ("GET", "/v1/models")])
