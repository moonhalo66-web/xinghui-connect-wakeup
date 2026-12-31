"""Validate the selected QQ backend before persisting a local override."""
import argparse
from datetime import datetime

import requests
import xh_config as xc
from xinghui_io import save_json


def switch(target):
    cfg = xc.config(required=True)
    xc.validate(cfg, check_backend=False)
    name = xc.backend(cfg, "configured") if target == "default" else target
    xc.check_provider(name, cfg)
    if name == "dsh":
        import dsh_brain
        if not dsh_brain.health():
            raise ValueError("Harness 桥未就绪")
    save_json(xc.DATA / "brain_switch.json", {"target": target, "updatedAt": datetime.now().isoformat(timespec="seconds")})
    return name


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("target", nargs="?", choices=sorted(xc.API_BACKENDS | xc.BRIDGE_BACKENDS | {"default"}))
    target = p.parse_args().target
    try:
        print("QQ 后端", switch(target) if target else xc.backend(xc.config(required=True)))
    except (ValueError, OSError, requests.RequestException) as exc:
        p.error(f"未切换。{exc}")
