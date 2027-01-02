"""Offline installation, configuration checks, and local diagnostics for XingHui v2.0."""
from __future__ import annotations

import argparse
import sys

import xh_config as xc


def init() -> None:
    xc.ROOT.mkdir(exist_ok=True, parents=True)
    for src, dst in [
        ("config.example.json", "active_brain.json"),
        (".env.example", ".env"),
        ("persona.example.txt", "persona.txt"),
    ]:
        try:
            with (xc.ROOT / dst).open("xb") as out:
                out.write((xc.CODE / src).read_bytes())
            print("已创建", dst)
        except FileExistsError:
            print("保留已有文件", dst)


def check() -> None:
    cfg = xc.config(required=True)
    xc.validate(cfg)
    from setup_assistant import optional_checks

    optional_checks(cfg)
    import chat_archive  # noqa: F401
    import gateway_queue  # noqa: F401
    import memory_v2  # noqa: F401
    import openai_brain_adapter  # noqa: F401
    import plugin_manager  # noqa: F401
    import xinghui_qq_bot  # noqa: F401

    print("配置及核心导入通过，未连接外部服务。")
    print("后端", xc.backend(cfg))
    print("Webhook", f"http://127.0.0.1:{cfg.get('qq_webhook_port', 8080)}/")
    print("OneBot 端口", xc.onebot_port(cfg))
    print(
        "功能开关",
        f"plugins={bool(cfg.get('enable_plugins'))} "
        f"memory={bool(cfg.get('enable_memory'))} "
        f"archive={bool(cfg.get('enable_archive'))}",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "configure", "check", "doctor"))
    action = parser.parse_args(argv).action
    try:
        if action == "init":
            init()
        elif action == "configure":
            from setup_assistant import configure

            init()
            configure()
        elif action in ("check", "doctor"):
            check()
            if action == "doctor":
                from setup_assistant import doctor

                doctor()
    except (ValueError, OSError, ImportError, EOFError) as exc:
        sys.exit(f"未完成，{exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
