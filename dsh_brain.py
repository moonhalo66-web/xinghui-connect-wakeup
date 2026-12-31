"""Local Harness bridge. Credentials stay in the user's own discovery file."""
import json
import os
from pathlib import Path
from urllib.parse import urlparse
import uuid
import requests

import xh_config as xc
from xinghui_io import save_json, state_lock


def discovery():
    path = Path(os.getenv("DSH_BRIDGE_FILE") or Path.home() / ".dsh" / "bridge.json")
    if not path.is_file():
        raise ValueError("未找到本机 DSH bridge.json，外部桥需自行安装，内置文字桥使用 switch_brain.py harness")
    info = json.loads(path.read_text(encoding="utf-8-sig"))
    url = urlparse(info.get("url", ""))
    if url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"} or not info.get("token"):
        raise ValueError("DSH 桥地址或令牌配置无效")
    return info


def call(path, payload=None):
    info = discovery()
    with requests.Session() as session:
        session.trust_env = False
        res = session.request("GET" if payload is None else "POST", info["url"].rstrip("/") + path,
                              headers={"Authorization": "Bearer " + info["token"]}, json=payload,
                              allow_redirects=False, timeout=5 if payload is None else 25)
        if not 200 <= res.status_code < 300:
            raise ValueError(f"桥接服务返回 HTTP {res.status_code}")
        return res.json()


def health():
    return bool(call("/health").get("ok"))


def deliver(message_payload, route_key=None, title_hint="", memory_query=""):
    if not route_key:
        return False, "缺少 QQ 会话"
    from shared_memory import bridge
    cfg = xc.config(required=True)
    context, _ = bridge.prepare(route_key, "", memory_query)
    path = xc.DATA / "dsh_sessions.json"
    route = f"{cfg['bot_qq']}:{route_key}"
    with state_lock(path, timeout=60):
        sessions = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        body = dict(prompt=xc.persona() + "\n" + message_payload + context, cwd=str(xc.CODE),
                    mode="queue", timeoutMs=1200000,
                    dedupeKey=str(uuid.uuid5(uuid.NAMESPACE_URL, route + message_payload)))
        if sessions.get(route):
            body["sessionId"] = sessions[route]
        out = call("/tasks", body)
        if out.get("status") == "failed" or not out.get("taskId"):
            return False, "Harness 未受理"
        if out.get("sessionId"):
            sessions[route] = out["sessionId"]
            save_json(path, sessions)
    return True, "Harness 已受理，等待会话执行"
