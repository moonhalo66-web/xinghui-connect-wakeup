# -*- coding: utf-8 -*-
"""OneBot v11 protocol validation, HMAC signature checks, and authorization guards."""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Any

import xh_config as xc


@dataclass(frozen=True)
class ParsedEvent:
    """Validated core routing fields extracted from an OneBot v11 webhook payload."""

    data: dict[str, Any]
    post_type: str
    user_id: int
    group_id: int
    message_id: int
    bot_qq: int


def verify_onebot_signature(body: bytes, signature_header: str, secret: str) -> bool:
    """Verify OneBot v11 `X-Signature: sha1=<hex>` HMAC header using constant-time compare."""
    if not secret:
        return True
    expected = "sha1=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha1).hexdigest()
    return hmac.compare_digest(expected.encode("utf-8"), (signature_header or "").encode("utf-8"))


def parse_onebot_payload(payload: Any, cfg: dict[str, Any]) -> ParsedEvent | None:
    """Validate payload structure and return a `ParsedEvent`, or `None` if meant for another bot.

    Raises `ValueError` / `KeyError` / `TypeError` on malformed requests so the HTTP handler
    can return `400 Bad Request`.
    """
    if not isinstance(payload, dict):
        return None
    bot_qq = int(cfg["bot_qq"])
    if int(payload.get("self_id", bot_qq)) != bot_qq:
        return None
    uid = int(payload.get("user_id") or 0)
    gid = int(payload.get("group_id") or 0)
    mid = int(payload.get("message_id") or 0)
    post_type = str(payload.get("post_type") or "")
    return ParsedEvent(
        data=payload,
        post_type=post_type,
        user_id=uid,
        group_id=gid,
        message_id=mid,
        bot_qq=bot_qq,
    )


def is_event_authorized(event: ParsedEvent, cfg: dict[str, Any]) -> bool:
    """Check whether an OneBot event passes harness/group/private allowlist rules."""
    if xc.backend(cfg) == "harness" and (event.group_id or event.user_id != int(cfg["owner_qq"])):
        return False
    if event.post_type == "request":
        return True
    if event.group_id and not xc.group_allowed(cfg, event.group_id):
        return False
    if not event.group_id and not xc.private_allowed(cfg, event.user_id):
        return False
    if event.post_type == "message":
        expected_type = "group" if event.group_id else "private"
        if event.data.get("message_type") != expected_type:
            return False
    return True
