"""Local first-run wizard and explicit read-only service checks."""
import getpass
import importlib.util
import os
import socket
import sys
from urllib.parse import urlparse

import requests
from dotenv import dotenv_values

import xh_config as xc
from xinghui_io import atomic_write, save_json


# Provider -> (key variable, optional model name). No credentials enter argv.
FIELDS = {
    "deepseek": ("DEEPSEEK_API_KEY", None),
    "qwen": ("DASHSCOPE_API_KEY", None),
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"),
    "openai": ("OPENAI_API_KEY", "OPENAI_MODEL"),
    "ollama": (None, "OLLAMA_MODEL"),
    "harness": ("DEEPSEEK_API_KEY", None),
}


def configure():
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
    if name == "harness":
        import harness_bridge
        harness_bridge.validate_install()
    cfg["brain_backend"] = name
    path = xc.ROOT / ".env"
    before = path.read_text(encoding="utf-8-sig")
    values = dotenv_values(path, encoding="utf-8-sig", interpolate=False)
    updates = {}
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
        atomic_write(str(path), ("\n".join(lines) + "\n").encode())
    save_json(xc.CONFIG, cfg)
    print("已保存本机设置。")
    if name == "openai":
        print("兼容接口若使用自定义地址，请在 .env 核对 OPENAI_BASE_URL。")


def optional_checks(cfg):
    if cfg.get("enable_diary_sync") and not cfg.get("enable_memory"):
        raise ValueError("启用日记同步前请先设置 enable_memory")
    if cfg.get("enable_bilibili"):
        xc.validate_bilibili(cfg)
    if cfg.get("enable_douyin"):
        if not (cfg.get("owner_douyin_name") and cfg.get("owner_douyin_id")):
            raise ValueError("请填写抖音联系人名称和 ID")
        if not importlib.util.find_spec("playwright"):
            raise ValueError("请先运行 python install.py --social")
    if cfg.get("enable_bilibili") or cfg.get("enable_douyin"):
        name = xc.backend(cfg, "social")
        if name not in xc.API_BACKENDS or name == "harness":
            raise ValueError("其他平台需要普通文字后端，QQ 可用 switch_brain.py 单独切换到 Harness")
        xc.check_provider(name, cfg)
    ports = {cfg.get("qq_webhook_port", 8080), xc.onebot_port()}
    for ch, default in (("douyin", 8081), ("bilibili", 8082)):
        if cfg.get("enable_" + ch):
            p = cfg.get(ch + "_api_port", default)
            if type(p) is not int or not 1 <= p <= 65535 or p in ports:
                raise ValueError(f"{ch} 监听端口无效或冲突")
            ports.add(p)


def onebot(session, cfg):
    base = xc.onebot_url(cfg)
    if urlparse(base).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("自动检查仅连接本机 OneBot")
    for op in ("get_login_info", "get_status"):
        response = session.post(base + "/" + op, json={}, headers=xc.onebot_headers(),
                                timeout=5, allow_redirects=False)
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


def models(session, cfg):
    from openai_brain_adapter import settings
    backend = xc.backend(cfg)
    if backend == "dsh":
        import dsh_brain
        if not dsh_brain.health():
            raise ValueError("外部任务桥健康检查失败")
        return "外部桥在线，未执行任务"
    if backend in {"antigravity", "harness"}:
        return "本地组件已检查，未发起 Agent 会话"
    opts = settings(backend, cfg)
    headers = {}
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


def doctor():
    cfg = xc.config(required=True)
    failures = []
    with requests.Session() as session:
        session.trust_env = False
        checks = [("OneBot", lambda: onebot(session, cfg)), ("模型", lambda: models(session, cfg))]
        if cfg.get("enable_memory"):
            from shared_memory import bridge
            def memory():
                result = bridge.request("/health")
                if result.get("status") != "ok" or result.get("db") != str(xc.MEMORY / "selfmem.db"):
                    raise ValueError("记忆服务离线或数据库目录与本项目不符")
            checks.append(("记忆", memory))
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
