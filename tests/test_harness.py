"""Optional real SDK smoke test. The only model is an ephemeral local HTTP fixture."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import threading
import unittest

import harness_bridge


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, body))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        events = [
            dict(type="message_start", message=dict(id="msg_test", role="assistant", model=body["model"],
                 type="message", content=[], usage=dict(input_tokens=1, output_tokens=0))),
            dict(type="content_block_start", index=0, content_block=dict(type="text", text="")),
            dict(type="content_block_delta", index=0, delta=dict(type="text_delta", text="已收到。")),
            dict(type="content_block_stop", index=0),
            dict(type="message_delta", delta=dict(stop_reason="end_turn", stop_sequence=None),
                 usage=dict(output_tokens=1)),
            dict(type="message_stop")]
        for event in events:
            self.wfile.write(("event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n").encode())


@unittest.skipUnless(importlib.util.find_spec("deepseek_harness"), "optional Harness SDK not installed")
class BridgeTest(unittest.TestCase):
    def test_real_sdk_text_only(self):
        harness_bridge.validate_install()
        with ThreadingHTTPServer(("127.0.0.1", 0), Model) as service:
            service.calls = []
            threading.Thread(target=service.serve_forever, daemon=True).start()
            try:
                settings = dict(model="deepseek-flash", key="offline-fixture",
                                base=f"http://127.0.0.1:{service.server_port}")
                messages = [{"role": "user", "content": "你好，纸飞机"}]
                self.assertEqual(harness_bridge.run(messages, settings, 25), "已收到。")
                self.assertEqual(len(service.calls), 1)
                path, body = service.calls[0]
                self.assertIn("纸飞机", json.dumps(body["messages"], ensure_ascii=False))
                self.assertFalse(body.get("tools"))
            finally:
                service.shutdown()
