import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

ROOT = Path(__file__).resolve().parents[1]


class Embed(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        texts = body["input"]
        self.send_response(200)
        self.end_headers()
        vecs = [{"embedding": [1.0, 0.0, 0.0]} for _ in (texts if isinstance(texts, list) else [texts])]
        self.wfile.write(json.dumps({"data": vecs}).encode())


def has_node24():
    node = shutil.which("node")
    try:
        return bool(node) and int(subprocess.check_output([node, "-p", "process.versions.node.split('.')[0]"])) >= 24
    except (OSError, ValueError, subprocess.CalledProcessError):
        return False


@unittest.skipUnless(has_node24(), "Node 24+ required for optional memory integration")
class MemoryTest(unittest.TestCase):
    def test_fresh_install_write_search_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            url = f"http://127.0.0.1:{port}"
            srv = ThreadingHTTPServer(("127.0.0.1", 0), Embed)
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            env = {k: v for k, v in os.environ.items() if not k.startswith(("SELF_MEMORY_", "XINGHUI_"))}
            env.update(SELF_MEMORY_ROOT=tmp, SELF_MEMORY_PYTHON=sys.executable, PYTHONUTF8="1",
                       SELF_MEMORY_TOKEN="test", XINGHUI_BASE_DIR=tmp, SELF_MEMORY_API=url,
                       SELF_MEMORY_OLLAMA_URL=f"http://127.0.0.1:{srv.server_port}/v1/embeddings",
                       NO_PROXY="127.0.0.1,localhost")
            (root / "active_brain.json").write_text(json.dumps(dict(owner_qq=11111, bot_qq=22222, enable_memory=True)))
            cmd = [sys.executable, str(ROOT / "setup_local.py")]
            subprocess.run(cmd + ["memory-init"], env=env, check=True, capture_output=True, timeout=30)
            with (root / "service.log").open("wb") as log:
                child = subprocess.Popen(["node", str(ROOT / "self-memory/shadow-plugin/server.mjs"), str(port)],
                    stdout=log, stderr=subprocess.STDOUT, env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                try:
                    with requests.Session() as session:
                        session.trust_env = False
                        for _ in range(60):
                            if child.poll() is not None:
                                self.fail((root / "service.log").read_text(encoding="utf-8"))
                            try:
                                if session.get(url + "/health", timeout=1).ok:
                                    break
                            except requests.ConnectionError:
                                time.sleep(.1)
                        else:
                            self.fail("memory service timeout")
                    script = """
from shared_memory import bridge
ev = dict(message_type="private",user_id=11111,message_id=135,message="记住：我喜欢蓝色纸飞机")
assert bridge.submit_command(dict(ev, user_id=77777), 11111) is None
res = bridge.submit_command(ev, 11111)
assert res.get("ingested") is True, res
assert "蓝色纸飞机" in bridge.prepare("private_11111", "", "蓝色纸飞机")[0]
assert not bridge.prepare("group_33333", "", "蓝色纸飞机")[0]
"""
                    result = subprocess.run([sys.executable, "-c", script], env=env, cwd=ROOT,
                                            capture_output=True, timeout=25)
                    self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace") +
                                     (root / "service.log").read_text(encoding="utf-8")[-500:])
                    stats = subprocess.run(cmd + ["mcp"], env=env, capture_output=True, timeout=20,
                        input=b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"memory_stats","arguments":{}}}\n')
                    obj = json.loads(json.loads(stats.stdout)["result"]["content"][0]["text"])
                    self.assertEqual(obj["db"]["docs"], 1)
                finally:
                    child.terminate()
                    child.wait(10)
