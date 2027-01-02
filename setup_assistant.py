"""Local first-run wizard and explicit read-only service checks for XingHui v2.0."""
from __future__ import annotations

import getpass
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

import requests

try:
    from dotenv import dotenv_values
except ImportError:
    def dotenv_values(dotenv_path=None, encoding="utf-8-sig", interpolate=False):
        path = Path(dotenv_path) if dotenv_path else Path(".env")
        out: dict[str, str] = {}
        if not path.is_file():
            return out
        for raw in path.read_text(encoding=encoding, errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            out[k.strip()] = v
        return out

import xh_config as xc
from xinghui_io import atomic_write, save_json

# Provider -> (key variable, optional model name). No credentials enter argv.
FIELDS = {
    "deepseek": ("DEEPSEEK_API_KEY", None),
    "qwen": ("DASHSCOPE_API_KEY", None),
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"),
    "openai": ("OPENAI_API_KEY", "OPENAI_MODEL"),
    "ollama": (None, "OLLAMA_MODEL"),
}


def configure() -> None:
    cfg = xc.config(required=True)
    if not sys.stdin.isatty():
        raise ValueError("交互向导需要本机终端。自动安装请使用 python install.py")
    if cfg.get("owner_qq") and cfg.get("bot_qq"):
        print("已有两个账号，保留全部设置。修改请编辑 active_brain.json、.env 和 persona.txt。")
        return
    print("向导只补齐缺失的账号和模型设置。不会登录或发消息。")
    for field, who in (("owner_qq", "你自己的"), ("bot_qq", "机器人")):
        if not cfg.get(field):
            raw = input(f"{who} QQ 号（只输入数字）> ").strip()
            if not raw.isascii() or not raw.isdigit():
                raise ValueError("QQ 号需要纯数字")
            cfg[field] = int(raw)
    xc.validate(cfg, check_backend=False)
    default = cfg.get("brain_backend") or "deepseek"
    name = input("模型后端 " + "/".join(FIELDS) + f" [回车选择 {default}] > ").strip().lower() or default
    if name not in FIELDS:
        raise ValueError("未识别后端，请重新运行向导")
    cfg["brain_backend"] = name
    path = xc.ROOT / ".env"
    before = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    values = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
    updates: dict[str, str] = {}
    secret, model = FIELDS[name]
    for var in (model, secret, "ONEBOT_ACCESS_TOKEN", "ONEBOT_WEBHOOK_SECRET"):
        if not var or os.getenv(var) or values.get(var):
            continue
        if var == model:
            value = input(f"在你的服务中可用的 {var} > ").strip()
        else:
            suffix = "（OneBot 未启用此项时回车跳过）" if var.startswith("ONEBOT_") else "（隐藏输入）"
            value = getpass.getpass(f"{var} {suffix} > ").strip()
        if not value and not var.startswith("ONEBOT_"):
            raise ValueError(f"{var} 不能为空")
        if any(char in value for char in "\n\r\0"):
            raise ValueError("配置值不能包含换行或空字符")
        if value:
            updates[var] = value
    if updates:
        lines = before.splitlines()
        for k, value in updates.items():
            quoted = "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
            lines = [line for line in lines if line.partition("=")[0].strip() != k]
            lines.append(f"{k}={quoted}")
        atomic_write(str(path), ("\n".join(lines) + "\n").encode("utf-8"))
    save_json(xc.CONFIG, cfg)
    print("已保存本机设置。")
    if name == "openai":
        print("兼容接口若使用自定义地址，请在 .env 核对 OPENAI_BASE_URL。")


def optional_checks(cfg: dict) -> None:
    ext_mem = os.getenv("SELF_MEMORY_API", "").strip()
    if ext_mem:
        parsed = urlparse(ext_mem)
        if parsed.scheme != "http" or parsed.hostname not in xc.LOCAL_HOSTS or not parsed.port:
            raise ValueError("SELF_MEMORY_API 应为本机 http://127.0.0.1:端口")


def onebot(session: requests.Session, cfg: dict) -> None:
    base = xc.onebot_url(cfg)
    if urlparse(base).hostname not in xc.LOCAL_HOSTS:
        raise ValueError("自动检查仅连接本机 OneBot")
    for op in ("get_login_info", "get_status"):
        response = session.post(
            base + "/" + op,
            json={},
            headers=xc.onebot_headers(),
            timeout=5,
            allow_redirects=False,
        )
        if response.status_code in (401, 403):
            raise ValueError("请核对 ONEBOT_ACCESS_TOKEN")
        if response.status_code != 200:
            raise ValueError(f"OneBot {op} 返回 HTTP {response.status_code}")
        try:
            result = response.json()
        except ValueError:
            raise ValueError("该端口没有返回 OneBot JSON") from None
        if not isinstance(result, dict) or result.get("retcode") != 0 or not isinstance(result.get("data"), dict):
            raise ValueError("OneBot 接口不可用，请检查协议端和登录状态")
        data = result["data"]
        if op == "get_login_info" and str(data.get("user_id")) != str(cfg["bot_qq"]):
            raise ValueError("登录的机器人账号与 bot_qq 不符")
        if op == "get_status" and (data.get("online") is not True or data.get("good") is False):
            raise ValueError("协议端报告账号离线或状态异常")


def models(session: requests.Session, cfg: dict) -> str:
    backend = xc.backend(cfg)
    opts = xc.provider_settings(backend, cfg)
    headers: dict[str, str] = {}
    base = opts["base"]
    if opts["name"] == "anthropic":
        headers = {"x-api-key": opts["key"], "anthropic-version": "2023-06-01"}
        base = base.removesuffix("/messages")
    elif opts["key"]:
        headers["Authorization"] = "Bearer " + opts["key"]
    resp = session.get(base + "/models", headers=headers, timeout=8, allow_redirects=False)
    if resp.status_code != 200:
        raise ValueError(f"模型列表 HTTP {resp.status_code}，请核对服务、密钥及接口支持情况")
    try:
        names = {entry["id"] for entry in resp.json()["data"]}
    except (KeyError, ValueError, TypeError):
        raise ValueError("模型列表格式无法识别") from None
    if opts["model"] not in names:
        raise ValueError("列表中没有所选模型，请核对模型名或供应商的别名设置")
    return "可读取所选模型，未调用生成接口"


def doctor() -> None:
    cfg = xc.config(required=True)
    failures: list[str] = []
    with requests.Session() as session:
        session.trust_env = False
        checks = [("OneBot", lambda: onebot(session, cfg)), ("模型", lambda: models(session, cfg))]
        if cfg.get("enable_memory"):
            if os.getenv("SELF_MEMORY_API", "").strip():
                from shared_memory import bridge

                def ext_memory() -> str:
                    result = bridge.request("/health")
                    if result.get("status") != "ok":
                        raise ValueError("外部记忆桥返回非 ok 状态")
                    return "外部记忆桥在线"

                checks.append(("外部记忆桥", ext_memory))
            else:
                import memory_v2

                def builtin_memory() -> str:
                    txt = memory_v2.load_summary_text()
                    return f"内置 Memory V2 就绪 ({memory_v2.utf8_len(txt)}/{memory_v2.MAX_SUMMARY_BYTES} B)"

                checks.append(("记忆", builtin_memory))
        for label, fn in checks:
            try:
                print("[通过]", label, fn() or "状态正常")
            except requests.RequestException as exc:
                failures.append(f"{label} 连接失败 ({type(exc).__name__})，请核对地址、代理和服务状态")
            except ValueError as exc:
                failures.append(f"{label} {exc}")
    port = cfg.get("qq_webhook_port", 8080)
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", port)) == 0:
            failures.append(f"端口 {port} 已有程序监听。请确认网关未重复启动，或更换上报端口")
    print(f"请在协议端核对 HTTP 上报地址 http://127.0.0.1:{port}/ 。未测试入站消息，未发送消息。")
    if failures:
        raise ValueError(" / ".join(failures))
