"""Shared configuration for XingHui v2.0. Never write merged secrets to JSON."""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import urlparse

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(dotenv_path=None, override=False, interpolate=False, encoding="utf-8-sig"):
        """Minimal zero-dependency fallback when python-dotenv is not installed."""
        path = Path(dotenv_path) if dotenv_path else Path(".env")
        if not path.is_file():
            return False
        try:
            lines = path.read_text(encoding=encoding, errors="replace").splitlines()
        except OSError:
            return False
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[7:].strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            if key and (override or key not in os.environ):
                os.environ[key] = val
        return True

CODE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("XINGHUI_BASE_DIR") or CODE).expanduser().resolve()
load_dotenv(ROOT / ".env", override=False, interpolate=False, encoding="utf-8-sig")
CONFIG = ROOT / "active_brain.json"
DATA = ROOT / "data"
MEMORY = Path(os.environ.get("SELF_MEMORY_ROOT") or os.environ.get("SELF_MEMORY_DIR") or ROOT / "self-memory").resolve()

# Namespaces are deliberately disjoint. Never fall back to a different vendor's key.
PROVIDERS: dict[str, tuple[str, str, str]] = {
    "deepseek": ("DEEPSEEK", "https://api.deepseek.com/v1", "deepseek-flash"),
    "qwen": ("QWEN", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    "openai": ("OPENAI", "https://api.openai.com/v1", ""),
    "ollama": ("OLLAMA", "http://127.0.0.1:11434/v1", ""),
    "anthropic": ("ANTHROPIC", "https://api.anthropic.com/v1", ""),
}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
API_BACKENDS = {"openai", "deepseek", "ollama", "qwen", "anthropic", "claude"}


def config(required: bool = False) -> dict:
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if required:
            raise ValueError(f"缺少 {CONFIG}，请先运行 python setup_local.py init") from None
        cfg = {}
    if not isinstance(cfg, dict):
        raise ValueError("active_brain.json 必须是 JSON 对象")
    return cfg


def onebot_url(cfg: dict | None = None) -> str:
    if cfg is None:
        cfg = config()
    return str(os.getenv("ONEBOT_API_URL") or cfg.get("onebot_api") or "http://127.0.0.1:3000").rstrip("/")


def onebot_port(cfg: dict | None = None) -> int:
    url = urlparse(onebot_url(cfg))
    return url.port or (443 if url.scheme == "https" else 80)


def onebot_headers() -> dict[str, str]:
    token = os.getenv("ONEBOT_ACCESS_TOKEN", "").strip()
    return {"Authorization": "Bearer " + token} if token else {}


def backend(cfg: dict, channel: str = "qq") -> str:
    if channel == "qq":
        try:
            target = json.loads((DATA / "brain_switch.json").read_text(encoding="utf-8")).get("target")
            if target and target != "default":
                return str(target).strip().lower()
        except (FileNotFoundError, ValueError, OSError):
            pass
    return str(os.getenv("BRAIN_BACKEND") or cfg.get("brain_backend", "deepseek")).strip().lower() or "deepseek"


def group_allowed(cfg: dict, gid: int | str) -> bool:
    return int(gid) in cfg.get("allowed_groups", []) and int(gid) not in cfg.get("paused_groups", [])


def private_allowed(cfg: dict, uid: int | str) -> bool:
    return int(uid) > 0 and (
        int(uid) == int(cfg.get("owner_qq") or 0) or int(uid) in cfg.get("allowed_private", [])
    )


def provider_settings(name: str, cfg: dict) -> dict:
    """Resolve and strictly validate provider endpoint, key, model, and turn budget."""
    canon = "anthropic" if name == "claude" else name
    if canon not in PROVIDERS:
        raise ValueError(f"未知模型后端 {name!r}，支持: {', '.join(sorted(API_BACKENDS))}")
    prefix, default_url, default_model = PROVIDERS[canon]
    section = cfg.get(canon + "_backend", {})
    if not isinstance(section, dict):
        section = {}
    base = (os.getenv(prefix + "_BASE_URL") or section.get("base_url") or default_url).rstrip("/")
    model = (os.getenv(prefix + "_MODEL") or section.get("model") or default_model).strip()
    key_name = "DASHSCOPE_API_KEY" if canon == "qwen" else prefix + "_API_KEY"
    key = (os.getenv(key_name) or section.get("api_key") or "").strip()
    url = urlparse(base)
    if not url.hostname or url.username or url.query or url.fragment or (
        url.scheme != "https" and not (url.scheme == "http" and url.hostname in LOCAL_HOSTS)
    ):
        raise ValueError("模型地址需要 HTTPS 或本机 HTTP")
    if canon == "ollama" and url.hostname not in LOCAL_HOSTS:
        raise ValueError("Ollama 仅支持本机，远端请单独配置兼容接口")
    if canon in {"deepseek", "qwen", "anthropic"} and url.hostname != urlparse(default_url).hostname:
        raise ValueError("供应商与域名不匹配，请检查 " + prefix + "_BASE_URL")
    if canon == "openai" and url.hostname in {urlparse(PROVIDERS[p][1]).hostname for p in ("qwen", "anthropic", "deepseek")}:
        raise ValueError("请使用对应供应商的独立配置，移除旧 openai_backend 中的其他厂商地址")
    if canon != "ollama" and (not key or key.lower() in {"ollama", "your_api_key_here"}):
        raise ValueError("请填写 " + key_name)
    if not model:
        raise ValueError("请填写 " + prefix + "_MODEL")
    if canon == "anthropic" and not base.endswith(("/v1", "/v1/messages")):
        base += "/v1"
    limit = section.get("max_tokens", 1024) if canon == "anthropic" else None
    if canon == "anthropic" and (type(limit) is not int or limit < 1):
        raise ValueError("anthropic_backend.max_tokens 必须是正整数")
    return dict(
        name=canon,
        base=base,
        model=model,
        key=key,
        max_tokens=limit,
        turns=max(1, min(100, int(section.get("max_turns", 20)))),
    )


def check_provider(name: str, cfg: dict) -> None:
    provider_settings(name, cfg)


def validate(cfg: dict, check_backend: bool = True) -> None:
    for key in ("owner_qq", "bot_qq"):
        n = cfg.get(key)
        if type(n) is not int or n < 10000 or n in (100000001, 100000002):
            raise ValueError(f"请将 {key} 改成自己的整数 QQ 号")
    if cfg["owner_qq"] == cfg["bot_qq"]:
        raise ValueError("主人与机器人应使用不同账号")
    for k in ("allowed_groups", "paused_groups", "allowed_private"):
        vals = cfg.get(k, [])
        if not isinstance(vals, list) or any(type(v) is not int or v <= 0 for v in vals):
            raise ValueError(k + " 必须是正整数数组")
    if not isinstance(cfg.get("aliases", []), list) or not all(
        isinstance(v, str) and v.strip() for v in cfg.get("aliases", [])
    ):
        raise ValueError("aliases 应为非空名称列表或空列表")
    u = urlparse(onebot_url(cfg))
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.query or u.fragment:
        raise ValueError("OneBot 地址格式错误")
    port = cfg.get("qq_webhook_port", 8080)
    if type(port) is not int or not 1 <= port <= 65535 or port == (u.port or (443 if u.scheme == "https" else 80)):
        raise ValueError("Webhook 端口无效或与 OneBot 冲突")
    if check_backend:
        check_provider(backend(cfg), cfg)


def persona() -> str:
    try:
        return (ROOT / "persona.txt").read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return ""
