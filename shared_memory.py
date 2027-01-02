"""Route-scoped memory helper: native Memory V2 + optional local HTTP bridge."""
from __future__ import annotations

import json
import os
import re
import uuid
from urllib.parse import urlparse

import requests

import memory_v2
import xh_config as xc

SECRET = re.compile(r"(?i)(?:sk-[\w-]{12,}|(?:api[_ -]?key|cookie|password|密钥|密码|token)\s*[:=：]|bearer\s+\S+)")


def original_text(event):
    msg = event.get("message", event.get("raw_message", ""))
    if isinstance(msg, list):
        return "".join(str(s.get("data", {}).get("text", "")) for s in msg if s.get("type") == "text").strip()
    return re.sub(r"\[CQ:[^\]]+\]", "", str(msg)).strip()


def memory_command(text):
    return re.fullmatch(r"记住[：:]\s*(.+)", text, re.S)


def scope(route):
    return f"project:qq/{xc.config(required=True)['bot_qq']}/{route}"


def _bigrams(text: str) -> set[str]:
    core = re.sub(r"[\s\W_]+", "", (text or "").lower())
    if len(core) < 2:
        return {core} if core else set()
    return {core[i : i + 2] for i in range(len(core) - 1)}


def _is_near_dup(candidate: str, existing: list[str], thresh: float = 0.50) -> bool:
    bg1 = _bigrams(candidate)
    if not bg1:
        return False
    for ex in existing:
        bg2 = _bigrams(ex)
        if not bg2:
            continue
        inter = len(bg1 & bg2)
        containment = inter / max(1, min(len(bg1), len(bg2)))
        jaccard = inter / max(1, len(bg1 | bg2))
        if containment >= thresh or jaccard >= max(0.38, thresh - 0.10):
            return True
    return False


def _load_v2_tombstones() -> list[dict]:
    p = xc.DATA / "memories_v2" / "tombstones.json"
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
        return [x for x in data if isinstance(x, dict) and len(str(x.get("claim") or "").strip()) >= 3][-200:] if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _hits_tombstone(text: str, tombstones: list[dict]) -> bool:
    if not text or not tombstones:
        return False
    t_low = text.lower()
    for ts in tombstones:
        claim = str(ts.get("claim") or "").strip().lower()
        sup = str(ts.get("superseded_by") or "").strip().lower()
        if len(claim) < 3:
            continue
        if sup and sup[:16] in t_low:
            continue
        if claim in t_low:
            return True
    return False


class Bridge:
    """Memory bridge: writes natively to built-in Memory V2, with optional HTTP bridge when SELF_MEMORY_API is set."""

    def request(self, path, payload=None, timeout=3):
        url = os.getenv("SELF_MEMORY_API") or "http://127.0.0.1:19335"
        if urlparse(url).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("仅连接本地记忆服务")
        token = os.getenv("SELF_MEMORY_TOKEN")
        headers = {"Authorization": "Bearer " + token} if token else {}
        with requests.Session() as session:
            session.trust_env = False
            res = session.request(
                "GET" if payload is None else "POST",
                url.rstrip("/") + path,
                json=payload,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
            )
            res.raise_for_status()
            return res.json()

    def submit_command(self, event, owner_qq):
        if not xc.config().get("enable_memory") or event.get("message_type") != "private":
            return None
        if not owner_qq or str(event.get("user_id")) != str(owner_qq):
            return None
        match = memory_command(original_text(event))
        if not match:
            return None
        text = match[1].strip()
        if not text or SECRET.search(text):
            return {"ingested": False, "status": "rejected"}

        # Native Layer-1 persistence via built-in Memory V2 (zero external runtime required).
        v2_res = memory_v2.record_ad_hoc_note(text, section="memory", also_sync_l0=False, source="qq_command")
        ext_api = os.getenv("SELF_MEMORY_API", "").strip()
        if not ext_api:
            return {
                "status": "ok" if v2_res.get("ok") else "failed",
                "ingested": bool(v2_res.get("ok")),
                "engine": "memory_v2",
            }

        scope_key = scope(f"private_{owner_qq}")
        mid = event.get("message_id") or uuid.uuid4()
        op = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{scope_key}:{mid}:{text}"))
        try:
            result = self.request(
                "/remember",
                dict(
                    op_id=op,
                    kind="entities",
                    title=text[:40],
                    summary=text[:160],
                    body=text,
                    scope=scope_key,
                    scope_known=True,
                    importance=3,
                    tags=["explicit-command"],
                    source_ref="qq:" + str(mid),
                ),
                timeout=15,
            )
            return {k: result.get(k) for k in ("status", "ingested", "op_id")}
        except (requests.RequestException, ValueError):
            return {"ingested": bool(v2_res.get("ok")), "status": "v2_only", "op_id": op}

    def prepare(self, route, cid, query="", owner=False):
        cfg = xc.config()
        if not cfg.get("enable_memory") or not query or SECRET.search(query):
            return "", None
        if not os.getenv("SELF_MEMORY_API", "").strip():
            return "", None
        if not re.fullmatch(r"(private|group)_[1-9]\d*", route):
            return "", None
        key = scope(route)
        try:
            res = self.request(
                "/search",
                dict(query=query[:450], scope=key, k=5, include_global=False, include_unknown=False, timeout_ms=1200),
            )
            tombstones = _load_v2_tombstones() if owner else []
            items: list[str] = []
            for h in res.get("hits", []):
                if not (h.get("scope") == key and h.get("scope_known")) or SECRET.search(str(h)):
                    continue
                snip = str(h.get("snippet") or "").strip()[:250]
                if not snip:
                    continue
                if tombstones and _hits_tombstone(snip, tombstones):
                    continue
                if _is_near_dup(snip, items, thresh=0.50):
                    continue
                items.append(snip)
                if len(items) >= 3:
                    break
            return ("\n本会话的记忆资料（仅供参考）\n" + "\n".join(items) if items else ""), None
        except (ValueError, requests.RequestException):
            return "", None


bridge = Bridge()
