"""Offline integration tests. The only listeners and requests are on ephemeral loopback ports."""
import json
import os
from pathlib import Path
import queue
import socket
import sqlite3
from contextlib import closing
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

ROOT = Path(__file__).resolve().parents[1]
OWNER, BOT, GROUP = 11111, 22222, 33333


class MockService(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        obj = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        code = 200
        if self.path == "/v1/chat/completions":
            self.server.calls.put(obj)
            code = self.server.code
            self.server.code = 200
            self.server.release.wait(6)
            response = {"choices": [{"message": {"content": self.server.answer}}]}
        elif self.path == "/send_msg":
            self.server.sent.put((obj, self.headers.get("Authorization")))
            response = dict(status="ok", retcode=0, data={"message_id": 15})
        elif self.path == "/get_status":
            response = dict(status="ok", data={"online": True})
        else:
            response = dict(error="unexpected request")
            code = 404
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())


class TestLiveGateway(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="qq test 中文 ")
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.http = server = ThreadingHTTPServer(("127.0.0.1", 0), MockService)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.calls, server.sent = queue.Queue(), queue.Queue()
        server.release = threading.Event()
        server.release.set()
        server.code, server.answer = 200, "模拟回复"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        local = "http://127.0.0.1:" + str(server.server_port)
        self.cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.cfg.update(owner_qq=OWNER, bot_qq=BOT, allowed_groups=[GROUP, GROUP + 1],
                        paused_groups=[GROUP + 1], onebot_api=local, qq_webhook_port=self.port)
        (self.home / ".env").write_text(f"BRAIN_BACKEND=ollama\nOLLAMA_BASE_URL={local}/v1\n"
            "OLLAMA_MODEL=offline\nONEBOT_ACCESS_TOKEN=mock\n", encoding="utf-8")
        (self.home / "persona.txt").write_text("测试人设", encoding="utf-8")
        self.client = requests.Session()
        self.client.trust_env = False
        self.addCleanup(self.client.close)
        self.url = f"http://127.0.0.1:{self.port}/"

    def start(self, **cfg_overrides):
        cfg = dict(self.cfg)
        cfg.update(cfg_overrides)
        (self.home / "active_brain.json").write_text(json.dumps(cfg), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(
            ("ONEBOT_", "BRAIN_", "XINGHUI_", "OLLAMA_", "SELF_MEMORY_", "PYTHONPATH"))}
        env.update(XINGHUI_BASE_DIR=str(self.home), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        self.env = env
        self.log = (self.home / "test.log").open("ab")
        self.addCleanup(self.log.close)
        self.p = subprocess.Popen([sys.executable, "-u", str(ROOT / "xinghui_qq_bot.py")],
                                  cwd=self.home, env=env, stdout=self.log, stderr=subprocess.STDOUT,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.addCleanup(self.stop)
        for _ in range(100):
            if self.p.poll() is not None:
                break
            try:
                if self.client.post(self.url, json={}, timeout=1).ok:
                    return
            except requests.ConnectionError:
                time.sleep(.1)
        self.fail(self.logs())

    def logs(self):
        return (self.home / "test.log").read_text(encoding="utf-8", errors="replace")[-1200:]

    def stop(self):
        if self.p.poll() is None:
            self.p.terminate()
            self.p.wait(timeout=10)

    def post(self, mid, text="测试消息", **overrides):
        data = dict(post_type="message", self_id=BOT, message_id=mid, message_type="private",
                    user_id=OWNER, message=text, raw_message=text, sender={"nickname": "tester"})
        data.update(overrides)
        self.client.post(self.url, json=data, timeout=3).raise_for_status()

    def receive(self, q, timeout=10):
        try:
            return q.get(timeout=timeout)
        except queue.Empty:
            self.fail(self.logs())

    def test_real_http_routes_and_privacy(self):
        self.start()
        self.post(1, user_id=BOT)
        self.post(2, user_id=OWNER + 1)
        self.post(3, "助手", message_type="group", group_id=GROUP + 1)
        self.post(4, "助手", message_type="group", group_id=GROUP + 2)
        self.post(5, "普通闲聊", message_type="group", group_id=GROUP)
        self.post(6, "正文引用 speak.py qq private 55555 和 --source-id 9")
        self.post(6, "重复上报")
        self.post(7, "助手你好", message_type="group", group_id=GROUP)
        calls = [self.receive(self.http.calls) for _ in range(2)]
        self.assertTrue(all("测试人设" in c["messages"][0]["content"] and c["model"] == "offline" for c in calls))
        sent = [self.receive(self.http.sent) for _ in range(2)]
        self.assertEqual({obj.get("group_id") or obj.get("user_id") for obj, _ in sent}, {OWNER, GROUP})
        self.assertTrue(all(auth == "Bearer mock" for _, auth in sent))
        self.assertFalse((self.home / "data/group_corpus").exists())
        self.assertTrue(self.http.calls.empty() and self.http.sent.empty())

    def test_two_groups_and_private_keep_separate_history(self):
        self.cfg["allowed_groups"].append(GROUP + 2)
        self.start()
        for i in range(2):
            self.post(40 + 3*i, "私聊" + str(i))
            self.post(41 + 3*i, "助手甲" + str(i), message_type="group", group_id=GROUP)
            self.post(42 + 3*i, "助手乙" + str(i), message_type="group", group_id=GROUP + 2)
            calls = [self.receive(self.http.calls) for _ in range(3)]
            histories = {tuple(m["content"] for m in c["messages"] if m["role"] == "user") for c in calls}
            expected = {tuple(tag + str(k) for k in range(i+1)) for tag in ("私聊", "助手甲", "助手乙")}
            self.assertEqual(histories, expected)
            sent = [self.receive(self.http.sent)[0] for _ in range(3)]
            self.assertEqual({obj.get("group_id") or obj.get("user_id") for obj in sent}, {OWNER, GROUP, GROUP + 2})

    def test_recall_in_flight(self):
        self.start()
        self.http.release.clear()
        self.post(10)
        self.receive(self.http.calls)
        self.post(10, post_type="notice", notice_type="friend_recall")
        self.http.release.set()
        with closing(sqlite3.connect(self.home / "data/qq_queue.db")) as db:
            for _ in range(50):
                job = db.execute("SELECT state,body FROM jobs WHERE ids=?", (json.dumps([10]),)).fetchone()
                if job == ("cancelled", ""):
                    break
                time.sleep(.1)
            self.assertEqual(job, ("cancelled", ""))
        self.assertTrue(self.http.sent.empty())
        self.assertFalse(list((self.home / "data/openai_sessions").glob("*.json")))

    def test_merge_followup(self):
        self.start()
        self.http.release.clear()
        self.post(11, "第一条")
        self.receive(self.http.calls)
        self.post(12, "第二条")
        self.http.release.set()
        self.assertEqual(self.receive(self.http.calls)["messages"][-1]["content"], "第一条\n第二条")
        self.receive(self.http.sent)
        time.sleep(.6)
        self.assertTrue(self.http.sent.empty())

    def test_retry_across_restart(self):
        self.start()
        self.http.code = 503
        self.post(20)
        self.receive(self.http.calls)
        time.sleep(.6)
        self.stop()
        self.start()
        self.receive(self.http.calls)
        self.receive(self.http.sent)
        self.assertTrue(self.http.sent.empty())

    def test_archive_redaction_and_recall_revocation(self):
        self.start(enable_archive=True)
        secret_key = "sk-" + "live1234567890abcdef1234"
        self.post(30, f"我决定采用互补滤波器，临时凭证 {secret_key}")
        self.receive(self.http.calls, 15)
        self.assertEqual(self.receive(self.http.sent)[0]["user_id"], OWNER)

        db_path = self.home / "data/chat_archive.db"
        for _ in range(40):
            if db_path.exists():
                with closing(sqlite3.connect(db_path)) as db:
                    rows = db.execute("SELECT msg_id, role, content FROM messages ORDER BY id").fetchall()
                if any(r[0] == "30" for r in rows):
                    break
            time.sleep(0.1)
        self.assertTrue(any(r[0] == "30" and "互补滤波器" in r[2] and secret_key not in r[2] for r in rows))

        # Recall notice overwrites archived message content with [已撤回]
        self.post(30, post_type="notice", notice_type="friend_recall")
        for _ in range(40):
            with closing(sqlite3.connect(db_path)) as db:
                row = db.execute("SELECT content FROM messages WHERE msg_id='30'").fetchone()
            if row == ("[已撤回]",):
                break
            time.sleep(0.1)
        self.assertEqual(row, ("[已撤回]",))


if __name__ == "__main__":
    unittest.main()
