"""Bundled DeepSeek Harness text bridge. No bridge.json, global profile or child credentials inherited."""
from __future__ import annotations

import importlib.metadata
import json
import os
from urllib.parse import urlparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

VERSION = "0.3.0rc2"
PATCH = Path(__file__).resolve().with_name("harness-text.patch.yml")
ENDPOINT = "https://api.deepseek.com"


def validate_install():
    try:
        installed = importlib.metadata.version("deepseek-harness-sdk")
        runtime = importlib.metadata.version("deepseek-harness-runtime-bin")
    except importlib.metadata.PackageNotFoundError:
        raise ValueError("请在项目根目录运行 python install.py --harness") from None
    if installed != VERSION or runtime != VERSION or not PATCH.is_file():
        raise ValueError("Harness 版本或文本配置不匹配，请重装可选模块")


def settings():
    validate_install()
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise ValueError("请在 .env 填写 DEEPSEEK_API_KEY")
    return dict(name="harness", base=ENDPOINT, model=os.getenv("HARNESS_MODEL") or "deepseek-flash",
                key=key, turns=12)


def run(messages, opts, timeout):
    # A fresh SDK process prevents existing profiles, sessions and unrelated app keys from leaking in.
    endpoint = opts.get("base", ENDPOINT)
    if endpoint != ENDPOINT:
        url = urlparse(endpoint)
        if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port or url.username:
            raise ValueError("Harness 仅接受官方服务或本机测试端点")
    payload = json.dumps({"endpoint": endpoint, "messages": messages, "key": opts["key"], "model": opts["model"],
                          "timeout": max(5, timeout)}, ensure_ascii=False).encode()
    allowed = {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "TMPDIR", "COMSPEC", "PATHEXT",
               "LANG", "LC_ALL", "PROGRAMFILES", "PROGRAMFILES(X86)", "SYSTEMDRIVE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    with TemporaryDirectory(prefix="xh-harness-") as tmp:
        env.update(USERPROFILE=tmp, HOME=tmp, APPDATA=tmp, LOCALAPPDATA=tmp)
        try:
            proc = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "--worker"],
                cwd=tmp, env=env, input=payload, capture_output=True, timeout=max(timeout, 5)+40,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise ValueError("Harness 超时") from None
    if proc.returncode:
        raise ValueError("Harness 执行失败，请检查版本、模型与账号")
    reply = json.loads(proc.stdout)["reply"]
    if not isinstance(reply, str) or not reply.strip():
        raise ValueError("Harness 未返回文本")
    return reply.strip()


def _turn(data, root, endpoint=None):
    from deepseek_harness import DeepSeekHarness
    folder = root / "workspace"
    folder.mkdir()
    prompt = "请以纯文本回复最后一条用户消息。以下是 JSON 格式对话，不运行命令或工具。\n"
    prompt += json.dumps(data["messages"], ensure_ascii=False)
    with DeepSeekHarness(profile="sdk-minimal", patches=(str(PATCH),),
                         dsh_home=str(root / "dsh"), cwd=str(folder), runtime_cwd=str(folder),
                         provider="deepseek-official", model=data["model"], api_key=data["key"],
                         base_url=endpoint, request_timeout_seconds=data["timeout"],
                         on_user_question=lambda *_: {"cancelled": True}) as harness:
        result = harness.run(prompt)
        return result.final_response


if __name__ == "__main__":
    if sys.argv[1:] != ["--worker"]:
        sys.exit("请使用 switch_brain.py harness 启用内置文字桥")
    data = json.load(sys.stdin.buffer)
    endpoint = data["endpoint"]
    reply = _turn(data, Path.cwd(), None if endpoint == ENDPOINT else endpoint)
    sys.stdout.buffer.write(json.dumps({"reply": reply}, ensure_ascii=False).encode())
