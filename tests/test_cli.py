# -*- coding: utf-8 -*-
"""Unit tests for the unified xinghui CLI and extracted gateway package."""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import unittest
from contextlib import redirect_stdout

import xinghui_cli
from gateway.http_app import build_health_payload, resolve_bind_host
from gateway.protocol import is_event_authorized, parse_onebot_payload, verify_onebot_signature


class GatewayPackageTests(unittest.TestCase):
    def test_verify_onebot_signature(self):
        body = b'{"post_type":"message"}'
        secret = "unit-secret"
        sig = "sha1=" + hmac.new(secret.encode(), body, hashlib.sha1).hexdigest()
        self.assertTrue(verify_onebot_signature(body, sig, secret))
        self.assertFalse(verify_onebot_signature(body, "sha1=deadbeef", secret))
        self.assertTrue(verify_onebot_signature(body, "", ""))

    def test_parse_and_authorize_onebot_payload(self):
        cfg = {
            "bot_qq": 22222,
            "owner_qq": 11111,
            "allowed_groups": [33333],
            "paused_groups": [44444],
            "allowed_private": [],
            "brain_backend": "deepseek",
        }
        # Wrong bot id -> ignored
        self.assertIsNone(parse_onebot_payload({"self_id": 99999, "user_id": 11111}, cfg))

        # Owner private message -> allowed
        ev_priv = parse_onebot_payload(
            {"self_id": 22222, "post_type": "message", "message_type": "private", "user_id": 11111, "message_id": 1},
            cfg,
        )
        self.assertIsNotNone(ev_priv)
        self.assertTrue(is_event_authorized(ev_priv, cfg))

        # Stranger private message -> denied
        ev_stranger = parse_onebot_payload(
            {"self_id": 22222, "post_type": "message", "message_type": "private", "user_id": 55555, "message_id": 2},
            cfg,
        )
        self.assertFalse(is_event_authorized(ev_stranger, cfg))

        # Allowed group message -> allowed
        ev_grp = parse_onebot_payload(
            {"self_id": 22222, "post_type": "message", "message_type": "group", "user_id": 55555, "group_id": 33333, "message_id": 3},
            cfg,
        )
        self.assertTrue(is_event_authorized(ev_grp, cfg))

        # Paused group -> denied
        ev_paused = parse_onebot_payload(
            {"self_id": 22222, "post_type": "message", "message_type": "group", "user_id": 55555, "group_id": 44444, "message_id": 4},
            cfg,
        )
        self.assertFalse(is_event_authorized(ev_paused, cfg))

    def test_bind_host_and_health_payload(self):
        self.assertEqual(resolve_bind_host({"webhook_host": "0.0.0.0"}), "0.0.0.0")
        payload = build_health_payload({"brain_backend": "deepseek"})
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["version"], "2.0.1")
        self.assertEqual(payload["backend"], "deepseek")
        self.assertNotIn("owner_qq", payload)


class UnifiedCliTests(unittest.TestCase):
    def test_cli_version_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = xinghui_cli.main(["version", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["name"], "xinghui-connect-wakeup")
        self.assertEqual(data["version"], xinghui_cli.VERSION)
        self.assertEqual(data["plugin_api"], "1.0")

    def test_cli_plugins_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = xinghui_cli.main(["plugins", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        names = [p["name"] for p in data["plugins"]]
        self.assertIn("builtin_ping", names)

    def test_cli_memory_forwards_leading_flags(self):
        from unittest.mock import patch

        with patch.object(xinghui_cli, "_run_script", return_value=0) as run_mock:
            rc = xinghui_cli.main(["memory", "--vault", "work", "stats"])
        self.assertEqual(rc, 0)
        run_mock.assert_called_once_with("memory_v2.py", ["--vault", "work", "stats"])

    def test_static_gate_and_repo_map(self):
        from scripts import repo_map, static_gate

        ok, issues = static_gate.run_static_gate()
        self.assertTrue(ok, f"Static gate reported issues: {issues}")
        md = repo_map.generate_repo_map()
        self.assertIn("gateway/protocol.py", md)
        self.assertIn("hybrid_recall", md)
        self.assertLess(len(md.encode("utf-8")), 8192)


if __name__ == "__main__":
    unittest.main()
