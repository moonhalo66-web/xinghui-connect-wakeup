"""Isolation, routing and delivery contracts. No account or API key required."""
from pathlib import Path
import json
import os
import tempfile
import threading
from http.server import ThreadingHTTPServer
import unittest
import zipfile
from unittest.mock import patch

import xh_config as xc
import safety_guard as guard
import gateway_queue as jobs
import brain_wakeup as wake
import openai_brain_adapter as api
import switch_brain
import xinghui_guardian
from scripts import privacy_audit


class Contracts(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        root = Path(home.name)
        replacements = patch.multiple(xc, ROOT=root, DATA=root / "data", CONFIG=root / "active_brain.json")
        replacements.start()
        self.addCleanup(replacements.stop)
        self.cfg = dict(owner_qq=11111, bot_qq=22222, brain_backend="ollama", allowed_groups=[33333],
                        enable_douyin=True, owner_douyin_name="tester", owner_douyin_id="abc",
                        enable_bilibili=True, owner_bilibili_id="44444")
        xc.CONFIG.write_text(json.dumps(self.cfg))
        clean = patch.dict(os.environ, {"OLLAMA_MODEL": "test"}, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def test_owner_is_current_and_never_zero(self):
        sample = "主人，RTX 4090"
        for invalid in [0, "0", None, "", -1, False]:
            xc.CONFIG.write_text(json.dumps(dict(self.cfg, owner_qq=invalid)))
            for uid in [invalid, "0", 0, None]:
                redacted = guard.sanitize_public_text(sample, "qq_private", target_id=uid)
                self.assertNotIn("主人", redacted.text)
                self.assertNotIn("RTX", redacted.text)
        for owner, other in [(11111, 12345), (12345, 11111)]:
            xc.CONFIG.write_text(json.dumps(dict(self.cfg, owner_qq=owner)))
            self.assertEqual(guard.sanitize_public_text(sample, "qq_private", target_id=str(owner)).text, sample)
            self.assertNotIn("RTX", guard.sanitize_public_text(sample, "qq_private", target_id=other).text)
            self.assertNotIn("RTX", guard.sanitize_public_text(sample, "qq_group", target_id=owner).text)
            key = "sk-" + "test-" * 6
            self.assertNotIn(key, guard.sanitize_public_text(key, "qq_private", target_id=owner).text)

    def test_social_owner_uses_exact_id_only(self):
        for channel, field, uid in [("douyin", "owner_douyin_id", "abc"), ("bilibili", "owner_bilibili_id", "44444")]:
            name = self.cfg["owner_douyin_name"]
            official = guard.sanitize_public_text("主人 RTX 4090", channel, name, uid)
            self.assertIn("Owner", official.text)
            self.assertNotIn("RTX", official.text)
            for wrong in [0, "0", "", None, uid + "x", name]:
                self.assertNotIn("Owner", guard.sanitize_public_text("主人", channel, name, wrong).text)
            xc.CONFIG.write_text(json.dumps(dict(self.cfg, **{field: "0"})))
            self.assertNotIn("Owner", guard.sanitize_public_text("主人", channel, name, "0").text)
            self.assertNotIn("Owner", guard.sanitize_public_text("主人", channel, name, uid).text)
            xc.CONFIG.write_text(json.dumps(self.cfg))

    def test_owner_negation_is_local(self):
        for phrase in ["谁是主人", "哪来的主人", "什么主人", "没有主人", "才不叫主人"]:
            out = guard.sanitize_public_text(phrase + "？主人，早！", "qq_group")
            self.assertEqual(out.text, phrase + "？Owner，早！")
            self.assertFalse(guard.sanitize_public_text(phrase, "qq_group").triggered)
        self.assertTrue(guard.sanitize_public_text("主人", "qzone").blocked)

    def test_guard_denial_sends_nothing_and_writes_no_history(self):
        for result in [guard.SanitizeResult("非空", blocked=True, block_reason="测试规则"), guard.SanitizeResult("  ")]:
            with patch.object(guard, "sanitize_public_text", return_value=result) as check, \
                    patch.object(api, "complete", return_value="原始私信"), \
                    patch.object(api.requests.Session, "post") as post, self.assertLogs(api.__name__) as log:
                ok, _ = api.deliver("消息", "douyin_private_abc", channel="douyin")
                self.assertFalse(ok)
                self.assertEqual(check.call_args.kwargs["target_name"], "tester")
                self.assertEqual(check.call_args.kwargs["target_id"], "abc")
                self.assertNotIn("原始私信", str(log.output))
                if result.blocked:
                    self.assertIn("测试规则", str(log.output))
                post.assert_not_called()
                self.assertFalse(list(xc.DATA.rglob("*.json")))

    def test_anthropic_max_tokens(self):
        os.environ.update(ANTHROPIC_API_KEY="mock", ANTHROPIC_MODEL="offline")
        for config, limit in [({}, 1024), ({"anthropic_backend": {"max_tokens": 2350}}, 2350)]:
            opts = api.settings("anthropic", config)
            with patch.object(api.requests.Session, "post") as post:
                post.return_value.status_code = 200
                post.return_value.json.return_value = {"content": [{"type": "text", "text": "ok"}]}
                msgs = [{"role": "system", "content": "test"}, {"role": "user", "content": "hi"}]
                self.assertEqual(api.complete(opts, msgs, 4), "ok")
                self.assertEqual(post.call_args.kwargs["json"]["max_tokens"], limit)
        for invalid in [0, -1, True, "200", 1.5]:
            with self.assertRaises(ValueError):
                api.settings("claude", {"anthropic_backend": {"max_tokens": invalid}})

    def test_queue_wal_and_partial_recall_at_send(self):
        route = "private_11111"
        recalled = set()
        def generate(body, route, **kwargs):
            recalled.add(71)
            self.assertFalse(kwargs["before_send"]())
            return False, "deferred"
        with patch.object(jobs, "DEBOUNCE", 0), patch.object(jobs, "is_message_recalled", side_effect=recalled.__contains__):
            jobs.enqueue(self.cfg, route, [71], "撤回")
            jobs.enqueue(self.cfg, route, [72], "保留")
            with patch.object(api, "deliver", side_effect=generate):
                jobs.process(route)
            with jobs.db() as conn:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
                rows = conn.execute("SELECT state,body FROM jobs ORDER BY id")
                self.assertEqual([tuple(r) for r in rows], [("cancelled", ""), ("pending", "保留")])
            with patch.object(api, "complete", return_value="收到") as model, patch.object(api, "send_text", return_value=True) as send:
                jobs.process(route)
                jobs.process(route)
                self.assertEqual(model.call_args.args[1][-1]["content"], "保留")
                send.assert_called_once()

    def test_template_has_no_live_targets(self):
        cfg = json.loads((xc.CODE / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["allowed_groups"], [])
        self.assertFalse(any(v for k, v in cfg.items() if k.startswith("enable_")))
        with self.assertRaises(ValueError):
            xc.validate(cfg)

    def test_qwen_ignores_other_providers(self):
        os.environ.update(OPENAI_BASE_URL="https://api.deepseek.com/v1", OPENAI_MODEL="other",
                          OPENAI_API_KEY="other", DASHSCOPE_API_KEY="qwen-test")
        opts = api.settings("qwen", {"openai_backend": {"model": "unrelated"}})
        self.assertEqual((opts["base"], opts["model"], opts["key"]),
                         ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus", "qwen-test"))
        del os.environ["DASHSCOPE_API_KEY"]
        with self.assertRaises(ValueError):
            api.settings("qwen", {})

    def test_wrong_endpoint_or_missing_secret_fails_before_network(self):
        with self.assertRaises(ValueError):
            api.settings("deepseek", {})
        with self.assertRaises(ValueError):
            api.settings("openai", {"openai_backend": dict(base_url="https://api.deepseek.com/v1",
                                                           model="test", api_key="test")})

    def test_separate_platforms(self):
        for channel, route, expected in [
            ("qq", "private_11111", ("private", 11111)), ("qq", "group_33333", ("group", 33333)),
            ("bilibili", "bilibili_private_44444", ("bilibili", "44444")),
            ("douyin", "douyin_private_abc", ("douyin", "tester"))]:
            with patch.object(api, "complete", return_value="hello"), patch.object(api, "send_text", return_value=True) as send:
                self.assertTrue(wake.wake_xinghui("test", route_key=route, channel=channel)[0])
                self.assertEqual(send.call_args.args[0], expected)
        for route in ("", "master", "daily_routine", "bilibili_notifications", "bilibili_private_44444"):
            with self.assertRaises(ValueError):
                api.destination(route, self.cfg, "qq")

    def test_silent_deferred_failed_do_not_advance_history(self):
        with patch.object(api, "complete", return_value="SILENT") as model, patch.object(api, "send_text", return_value=False) as send:
            self.assertEqual(api.deliver("test", "private_11111"), (True, "silent"))
            model.return_value = "回答"
            self.assertEqual(api.deliver("test", "private_11111", before_send=lambda: False), (False, "deferred"))
            send.assert_not_called()
            self.assertFalse(api.deliver("test", "private_11111")[0])
            self.assertFalse(list(xc.DATA.rglob("*.json")))

    def test_only_inference_timeouts_are_retried(self):
        route = "private_11111"
        with patch.object(jobs, "DEBOUNCE", 0), patch.object(api, "complete", side_effect=api.requests.Timeout) as model, \
                patch.object(api, "send_text", side_effect=api.requests.Timeout) as send:
            jobs.enqueue(self.cfg, route, [9], "消息")
            jobs.process(route)
            with jobs.db() as conn:
                self.assertEqual(tuple(conn.execute("SELECT state,retries FROM jobs").fetchone()), ("pending", 1))
                conn.execute("UPDATE jobs SET due=0")
            send.assert_not_called()
            model.side_effect = None
            model.return_value = "回复"
            jobs.process(route)
            jobs.process(route)
            send.assert_called_once()
            with jobs.db() as conn:
                self.assertEqual(tuple(conn.execute("SELECT state,body FROM jobs").fetchone()), ("failed", ""))
            self.assertFalse(list(xc.DATA.rglob("*.json")))

    def test_switch_failure_preserves_old_choice(self):
        switch_brain.switch("ollama")
        with self.assertRaises(ValueError):
            switch_brain.switch("dsh")
        self.assertEqual(xc.backend(self.cfg), "ollama")

    def test_harness_only_overrides_qq(self):
        import dsh_brain
        self.cfg.update(mode="full")
        xc.CONFIG.write_text(json.dumps(self.cfg))
        with patch.object(dsh_brain, "discovery"), patch.object(dsh_brain, "health", return_value=True):
            switch_brain.switch("dsh")
        with patch.object(dsh_brain, "deliver", return_value=(True, "accepted")) as dsh:
            self.assertTrue(wake.wake_xinghui("test", route_key="private_11111", channel="qq")[0])
            dsh.assert_called_once()
        self.assertEqual(xc.backend(self.cfg, "bilibili"), "ollama")
        self.assertEqual(switch_brain.switch("default"), "ollama")

    def test_memory_command_does_not_swallow_adjacent_chat(self):
        self.cfg["enable_memory"] = True
        xc.CONFIG.write_text(json.dumps(self.cfg))
        route = "private_11111"
        with patch.object(jobs, "DEBOUNCE", 0), patch.object(jobs.bridge, "prepare", return_value=("", None)), \
                patch.object(jobs.bridge, "submit_command", return_value={"ingested": True}) as remember, \
                patch.object(api, "complete", return_value="回复") as model, \
                patch.object(api, "send_text", return_value=True) as send:
            for mid, text in enumerate(["问题一", "记住：测试", "问题二"], 1):
                jobs.enqueue(self.cfg, route, [mid], text)
            for _ in range(3):
                jobs.process(route)
            self.assertEqual([call.args[1] for call in send.call_args_list], ["回复", "已保存。", "回复"])
            self.assertEqual(model.call_count, 2)
            remember.assert_called_once()
            self.assertEqual(remember.call_args.args[0]["message"], "记住：测试")

    def test_change_account_in_flight_cancels_send(self):
        def switch_account(*args):
            xc.CONFIG.write_text(json.dumps(dict(self.cfg, bot_qq=22223)))
            return "回复"
        with patch.object(api, "complete", side_effect=switch_account), patch.object(api, "send_text") as send:
            self.assertEqual(api.deliver("hello", "private_11111"), (False, "cancelled"))
            send.assert_not_called()

    def local_service(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server.server_port

    def test_bilibili_local_private_only(self):
        import bilibili_manager as bili
        port = self.local_service(bili.BiliNerveHTTPHandler)
        self.cfg["bilibili_api_port"] = port
        with patch.object(bili, "api_send_private_msg", return_value={"ok": True}) as send, \
                patch.object(bili, "api_send_dynamic", return_value={"ok": True}) as public:
            self.assertTrue(api.send_text(("bilibili", "44444"), "你好", self.cfg))
            self.assertFalse(api.send_text(("bilibili", "55555"), "越界", self.cfg))
            send.assert_called_once_with("44444", "你好")
            with api.requests.Session() as session:
                session.trust_env = False
                res = session.post(f"http://127.0.0.1:{port}/send_dynamic", json={"text": "test"}, timeout=3)
            self.assertEqual(res.status_code, 403)
            public.assert_not_called()

    def test_douyin_local_recipient(self):
        import douyin_manager as dy
        port = self.local_service(dy.NerveHTTPHandler)
        self.cfg["douyin_api_port"] = port

        def receive(cmd):
            cmd["holder"]["result"] = {"ok": True}
            cmd["event"].set()

        with patch.object(dy.cmd_queue, "put", side_effect=receive) as send:
            self.assertTrue(api.send_text(("douyin", "tester"), "你好", self.cfg))
            self.assertFalse(api.send_text(("douyin", "stranger"), "越界", self.cfg))
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0]["target"], "tester")

    def test_guardian_defaults(self):
        cfg = dict(self.cfg, qq_webhook_port=3201, onebot_api="http://127.0.0.1:3200")
        self.assertEqual(xinghui_guardian.services(cfg), {"qq": ("xinghui_qq_bot.py", 3201)})

    def test_weather_is_opt_in_and_separates_locations(self):
        import weather_service
        import life_rhythm
        with patch.object(weather_service, "CACHE_FILE", str(xc.DATA / "weather.json")), \
                patch.object(weather_service, "_fetch_cma_live") as cma, \
                patch.object(weather_service, "_fetch_open_meteo", return_value={"weather": "晴"}) as meteo, \
                patch.object(life_rhythm.urllib.request, "build_opener") as opener:
            with self.assertRaises(ValueError):
                weather_service.get_local_weather()
            self.assertEqual(life_rhythm.get_ambient_weather({"weather_cache": {"desc": "旧位置"}}), {})
            opener.assert_not_called()
            cma.assert_not_called()
            meteo.assert_not_called()
            os.environ.update(XINGHUI_WEATHER_LAT="0", XINGHUI_WEATHER_LON="1")
            self.assertIn("晴", weather_service.format_group_instant_weather())
            self.assertIn("晴", weather_service.format_group_instant_weather())
            meteo.assert_called_once_with(0, 1)
            os.environ["XINGHUI_WEATHER_LON"] = "2"
            weather_service.get_local_weather()
            self.assertEqual(meteo.call_count, 2)
            cma.assert_not_called()
            os.environ["XINGHUI_WEATHER_LAT"] = "91"
            with self.assertRaises(ValueError):
                xc.weather_location()
            del os.environ["XINGHUI_WEATHER_LAT"], os.environ["XINGHUI_WEATHER_LON"]
            os.environ["XINGHUI_WEATHER_STATION"] = "1" * 9
            cma.return_value = {"weather": "阴"}
            self.assertIn("阴", weather_service.format_group_instant_weather())
            cma.assert_called_once_with("1" * 9)
            self.assertEqual(meteo.call_count, 2)

    def test_archive_scans_ignored_files_and_location_literals(self):
        path = xc.ROOT / "sample.zip"
        with zipfile.ZipFile(path, "w") as bundle:
            bundle.writestr("repo/.git/HEAD", "ref")
            bundle.writestr("repo/.env", "hidden")
            bundle.writestr("repo/config.example.json", "{}")
            bundle.writestr("repo/weather.py", "LOCAL_LAT = " + "11.111")
            bundle.writestr("repo/guard.py", '"nickname" in ' + "target_name.lower()")
            bundle.writestr("repo/example.py", "group_" + "7" * 9)
        files, flags = privacy_audit.scan_archive(path)
        self.assertEqual(len(files), 6)
        self.assertEqual({name for name, _, _ in flags}, set(files) - {"repo/config.example.json"})

    def test_privacy_patterns(self):
        for sample in ["qq group " + "7" * 10, "token = '" + "x" * 23 + "'", "sk-" + "y" * 32]:
            self.assertTrue(list(privacy_audit.inspect(sample)))
        for path in ["active_brain.json", "self-memory/shadow/inbox/ops.jsonl", "persona.txt"]:
            self.assertTrue(privacy_audit.PRIVATE.search(path))
