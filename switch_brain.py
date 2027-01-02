"""Validate the selected QQ backend before persisting a local override."""
from __future__ import annotations

import argparse
from datetime import datetime

import xh_config as xc
from xinghui_io import save_json


def switch(target: str) -> str:
    cfg = xc.config(required=True)
    xc.validate(cfg, check_backend=False)
    name = xc.backend(cfg, "configured") if target == "default" else target
    xc.check_provider(name, cfg)
    save_json(
        xc.DATA / "brain_switch.json",
        {"target": target, "updatedAt": datetime.now().isoformat(timespec="seconds")},
    )
    return name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", choices=sorted(xc.API_BACKENDS | {"default"}))
    target = parser.parse_args(argv).target
    try:
        print("QQ 后端", switch(target) if target else xc.backend(xc.config(required=True)))
    except (ValueError, OSError) as exc:
        parser.error(f"未切换。{exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
