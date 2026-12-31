# -*- coding: utf-8 -*-
r"""撤回闸：主人撤回某条消息后，短时间内这条路由不许再往外发东西。

用法（供 xinghui_qq_bot.py / speak.py 共用）：
    mark("private_100000001", 60)      # 开闸 60 秒
    blocked("group_123") -> (True, 剩余秒数)
"""
import xh_config as xc
import json
import os
import time

GATE_FILE = str(xc.DATA / "recall_gate.json")
DEFAULT_SECONDS = 60


def _load() -> dict:
    try:
        with open(GATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: dict) -> None:
    os.makedirs(os.path.dirname(GATE_FILE), exist_ok=True)
    tmp = GATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, GATE_FILE)


def mark(route_key: str, seconds: int = DEFAULT_SECONDS) -> float:
    """给某条路由开闸，返回闸门关闭时间戳。"""
    until = time.time() + max(5, int(seconds))
    data = _load()
    data[str(route_key)] = until
    _save(data)
    return until


def blocked(route_key: str) -> tuple[bool, int]:
    """是否被闸住。(True, 剩余秒数)。过期的自动清掉。"""
    data = _load()
    until = float(data.get(str(route_key)) or 0)
    left = int(until - time.time())
    if left > 0:
        return True, left
    if until:
        data.pop(str(route_key), None)
        try:
            _save(data)
        except Exception:
            pass
    return False, 0


def clear(route_key: str) -> None:
    data = _load()
    if data.pop(str(route_key), None) is not None:
        _save(data)
