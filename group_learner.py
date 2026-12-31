# -*- coding: utf-8 -*-
r"""
星辉专属 · 群聊自进化学习与语境直觉模块 (group_learner.py)
定位：不是背台词、不是照抄模板，而是通过持续旁听群聊 + 定时复盘，
      摸透每个群的氛围、内部暗语/黑话、近期热聊线索和活跃群友脾气，
      让星辉在群聊中真正做到「懂语境、随机应变」。

核心闭环：
1. 0 Token 实时旁听采集：xinghui_qq_bot.py 收到群消息时调用 record_group_message()，
   极速追加至 data/group_corpus/<group_id>.jsonl（单群按写入计数周期性裁剪，保留最近 2000 条）。
2. 定时自动复盘消化：watch_life_rhythm() 定期调用 maybe_trigger_review()，
   当某群攒够足够新消息且达冷却间隔（或在每晚 22:20~23:05 复盘窗口），
   唤醒星辉本人用 daily_routine 会话复盘，提炼群氛围、内部梗、近期话题、群友脾气，
   保存至 data/group_profiles/<group_id>.json（群内暗语严格按群隔离，不跨群串味、不与 meme_radar 重复注入）。
3. 毫秒级按需语境注入：群聊唤醒前调用 build_group_context_hint()，
   仅注入极简群氛围 + 命中的本群暗语释义 + 当前发言人特点，严禁塞回复模板。

CLI 用法：
  python "group_learner.py" bootstrap [group_id]
  python "group_learner.py" digest <group_id> [--limit 80]
  python "group_learner.py" save <group_id> --vibe "..." --joke "词=意思" --topic "..." --quirk "昵称=特点" [--through-ts 123456.0]
  python "group_learner.py" inspect [group_id]
"""
from __future__ import annotations

import xh_config as xc

import argparse
import datetime
import json
import os
import re
import sys
import threading
import time
import urllib.request

if sys.platform == "win32":
    try:
        if sys.stdout:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if sys.stderr:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = str(xc.ROOT)
DATA_DIR = os.path.join(BASE_DIR, "data")
CORPUS_DIR = os.path.join(DATA_DIR, "group_corpus")
PROFILES_DIR = os.path.join(DATA_DIR, "group_profiles")
STATE_FILE = os.path.join(DATA_DIR, "group_learner_state.json")
ACTIVE_BRAIN_FILE = os.path.join(BASE_DIR, "active_brain.json")
RANDOM_GROUPS_FILE = os.path.join(DATA_DIR, "random_chat_groups.json")

MAX_CORPUS_LINES = 2000
TRIM_CHECK_EVERY = 100
MIN_NEW_MSGS_FOR_REVIEW = 90
REVIEW_COOLDOWN_SEC = 12 * 3600.0
NIGHTLY_MIN_NEW_MSGS = 30

_IO_LOCK = threading.RLock()
_WRITE_COUNTS: dict[int, int] = {}
_PROFILE_KW_CACHE: dict[int, tuple[float, list[str]]] = {}
_SESSION_STATIC_HINT_STATE: dict[tuple[int, str], tuple[int, str]] = {}


def get_group_dynamic_keywords(group_id: int | str, ttl: float = 60.0) -> list[str]:
    """零开销提取指定群最近学到的内部梗、热词与近期话题关键词（60s 内存缓存），供动态插话评分器使用。"""
    try:
        gid = int(group_id)
    except Exception:
        return []
    now = time.time()
    cached = _PROFILE_KW_CACHE.get(gid)
    if cached and (now - cached[0]) < ttl:
        return list(cached[1])
    prof = _load_json(_profile_path(gid), {})
    kws: list[str] = []
    if isinstance(prof, dict):
        jokes = prof.get("inside_jokes") or prof.get("jokes") or {}
        if isinstance(jokes, dict):
            for k in jokes.keys():
                s = str(k).strip()
                if 2 <= len(s) <= 16:
                    kws.append(s)
        elif isinstance(jokes, list):
            for item in jokes:
                s = str(item).split("=", 1)[0].strip()
                if 2 <= len(s) <= 16:
                    kws.append(s)
        for t in (prof.get("topics") or prof.get("recent_topics") or []):
            t_str = str(t.get("text") or t.get("topic") or "") if isinstance(t, dict) else str(t)
            for tok in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,10}", t_str):
                if tok not in kws:
                    kws.append(tok)
    kws = kws[:40]
    _PROFILE_KW_CACHE[gid] = (now, kws)
    return list(kws)

_SENSITIVE_RE = re.compile(
    r"(sk-[a-zA-Z0-9]{16,}|ghp_[a-zA-Z0-9]{20,}|password\s*[:=]|token\s*[:=]\s*\S{12,}|1[3-9]\d{9}|[1-9]\d{5}(19|20)\d{2}[01]\d[0-3]\d\d{3}[\dXx])",
    re.IGNORECASE,
)


def _ensure_dirs() -> None:
    os.makedirs(CORPUS_DIR, exist_ok=True)
    os.makedirs(PROFILES_DIR, exist_ok=True)


def _corpus_path(group_id: int | str) -> str:
    return os.path.join(CORPUS_DIR, f"{int(group_id)}.jsonl")


def _profile_path(group_id: int | str) -> str:
    return os.path.join(PROFILES_DIR, f"{int(group_id)}.json")


def _load_json(path: str, default):
    with _IO_LOCK:
        if not os.path.exists(path):
            return default
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return json.load(f)
        except Exception:
            return default


def _save_json(path: str, obj) -> None:
    with _IO_LOCK:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def _extract_plain_text(raw_msg) -> str:
    """从 OneBot message（list 或 str）或纯文本提取干净口语内容。"""
    if isinstance(raw_msg, str):
        txt = re.sub(r"\[CQ:image[^\]]*\]", "[图]", raw_msg)
        txt = re.sub(r"\[CQ:face[^\]]*\]", "", txt)
        txt = re.sub(r"\[CQ:at,qq=(\d+)[^\]]*\]", r"@\1 ", txt)
        txt = re.sub(r"\[CQ:[^\]]+\]", "", txt)
        return re.sub(r"\s+", " ", txt).strip()
    if isinstance(raw_msg, list):
        parts: list[str] = []
        for seg in raw_msg:
            if not isinstance(seg, dict):
                continue
            t = seg.get("type")
            d = seg.get("data") or {}
            if t == "text":
                parts.append(str(d.get("text") or ""))
            elif t == "image":
                parts.append("[图]")
            elif t == "at":
                qq = str(d.get("qq") or "")
                if qq:
                    parts.append(f"@{qq} ")
        return re.sub(r"\s+", " ", "".join(parts)).strip()
    return ""


def record_group_message(
    group_id: int | str,
    user_id: int | str,
    sender_name: str,
    raw_message,
    msg_id: int | str | None = None,
    ts: float | None = None,
) -> bool:
    """0 Token 毫秒级旁听落盘。单群每写入 TRIM_CHECK_EVERY 条才检查一次裁剪，避免高频重写。"""
    try:
        gid = int(group_id)
        uid = int(user_id)
    except Exception:
        return False

    text = _extract_plain_text(raw_message)
    if not text or text in ("[图]", "[图][图]"):
        return False
    if len(text) > 260:
        text = text[:260] + "…"
    if _SENSITIVE_RE.search(text):
        return False

    rec = {
        "ts": round(float(ts if ts is not None else time.time()), 2),
        "mid": str(msg_id or ""),
        "uid": uid,
        "name": (sender_name or str(uid))[:24],
        "text": text,
    }

    with _IO_LOCK:
        _ensure_dirs()
        path = _corpus_path(gid)
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            return False

        cnt = _WRITE_COUNTS.get(gid, 0) + 1
        _WRITE_COUNTS[gid] = cnt
        if cnt % TRIM_CHECK_EVERY == 0:
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()
                if len(lines) > MAX_CORPUS_LINES + 200:
                    tmp = f"{path}.{os.getpid()}.tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.writelines(lines[-MAX_CORPUS_LINES:])
                    os.replace(tmp, path)
            except Exception:
                pass
    return True


def load_corpus(group_id: int | str, since_ts: float = 0.0, limit: int = 120) -> list[dict]:
    path = _corpus_path(group_id)
    rows: list[dict] = []
    seen_mids: set[str] = set()
    with _IO_LOCK:
        if not os.path.exists(path):
            return []
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    mid = str(obj.get("mid") or "")
                    if mid:
                        if mid in seen_mids:
                            continue
                        seen_mids.add(mid)
                    if float(obj.get("ts", 0)) > since_ts:
                        rows.append(obj)
        except Exception:
            return []
    rows.sort(key=lambda r: float(r.get("ts", 0)))
    return rows[-limit:] if limit > 0 else rows


def load_profile(group_id: int | str) -> dict:
    prof = _load_json(_profile_path(group_id), {})
    if not isinstance(prof, dict):
        prof = {}
    prof.setdefault("group_id", int(group_id))
    prof.setdefault("vibe", "")
    prof.setdefault("inside_jokes", [])  # [{"term": str, "meaning": str, "updated_at": str}]
    prof.setdefault("recent_topics", [])  # [{"text": str, "updated_at": str}]
    prof.setdefault("member_quirks", {})  # {"昵称或QQ": "简短说话特点"}
    prof.setdefault("updated_at", "")
    return prof


OWNER_QQ = int(xc.config().get("owner_qq") or 0)
_QUIRK_UID_RE = re.compile(r"^(\d{5,12})(?:\s*[\(（]([^\)）]+)[\)）])?$")
_QUIRK_SPLIT_RE = re.compile(r"[；;]\s*(?=\d{5,12}(?:\s*[\(（][^\)）]+[\)）])?\s*[=＝])")


def _expand_quirk_entries(quirks: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """展开可能被分号粘连的多人特点，清洗单条长度上限。"""
    expanded: list[tuple[str, str]] = []
    for raw_who, raw_desc in quirks or []:
        w0 = str(raw_who or "").strip()[:32]
        d0 = str(raw_desc or "").strip()
        if not w0 or not d0:
            continue
        parts = _QUIRK_SPLIT_RE.split(d0)
        first_desc = parts[0].strip().rstrip("；;")[:80]
        if first_desc:
            expanded.append((w0, first_desc))
        for seg in parts[1:]:
            seg = seg.strip().rstrip("；;")
            m = re.match(r"^(\d{5,12}(?:\s*[\(（][^\)）]+[\)）])?)\s*[=＝]\s*(.+)$", seg)
            if m:
                sw = m.group(1).strip()[:32]
                sd = m.group(2).strip()[:80]
                if sw and sd:
                    expanded.append((sw, sd))
    return expanded


def _resolve_quirk_target(who: str, members_data: dict) -> tuple[int | None, str]:
    """将 member_quirks 的键（QQ号 / QQ号(昵称) / 群昵称）解析为 (uid, hint_name)。"""
    clean_who = str(who or "").strip()
    if not clean_who:
        return None, ""
    m = _QUIRK_UID_RE.match(clean_who)
    if m:
        uid = int(m.group(1))
        nick = (m.group(2) or "").strip()
        return uid, nick

    low_who = clean_who.lower()
    exact_hits: list[tuple[int, str]] = []
    fuzzy_hits: list[tuple[int, str]] = []
    for uid_str, info in (members_data or {}).items():
        if not isinstance(info, dict) or not str(uid_str).isdigit():
            continue
        uid_int = int(uid_str)
        if uid_int == OWNER_QQ:
            continue
        nick = str(info.get("nickname") or "").strip()
        if not nick:
            continue
        low_nick = nick.lower()
        if low_nick == low_who:
            exact_hits.append((uid_int, nick))
        elif len(low_who) >= 2 and (low_who in low_nick or low_nick in low_who):
            fuzzy_hits.append((uid_int, nick))

    if len(exact_hits) == 1:
        return exact_hits[0]
    if not exact_hits and len(fuzzy_hits) == 1:
        return fuzzy_hits[0]
    return None, ""


def sync_quirks_to_members(quirks: list[tuple[str, str]]) -> list[dict]:
    """将复盘提炼的群友特点同步写入 group_members.json（手账数据源），保留历史演变轨迹。"""
    expanded = _expand_quirk_entries(quirks)
    if not expanded:
        return []
    synced: list[dict] = []
    try:
        import life_rhythm
        members_data = life_rhythm._load_group_members()
        for who, desc in expanded:
            if len(desc) < 4:
                continue
            uid, hint_name = _resolve_quirk_target(who, members_data)
            if uid is None or uid == OWNER_QQ:
                continue
            res = life_rhythm.update_member_impression(uid, desc, sender_name=hint_name)
            if res.get("ok"):
                synced.append({
                    "uid": str(uid),
                    "name": hint_name or str((members_data.get(str(uid)) or {}).get("nickname") or ""),
                    "traits": res.get("traits", desc),
                    "history_len": res.get("history_len", 1),
                })
                members_data = life_rhythm._load_group_members()
    except Exception:
        pass
    return synced


def sync_all_profiles_to_members() -> dict:
    """将 data/group_profiles/*.json 中已积累的群友印象按时间顺序全量回填同步到手账。"""
    _ensure_dirs()
    profiles: list[tuple[str, int, dict]] = []
    for fn in os.listdir(PROFILES_DIR):
        if not fn.endswith(".json"):
            continue
        stem = fn[:-5]
        if not stem.isdigit():
            continue
        prof = _load_json(os.path.join(PROFILES_DIR, fn), {})
        if isinstance(prof, dict):
            profiles.append((str(prof.get("updated_at") or ""), int(stem), prof))
    profiles.sort(key=lambda x: x[0])

    all_synced: dict[str, dict] = {}
    for _, gid, prof in profiles:
        mq = prof.get("member_quirks")
        if not isinstance(mq, dict) or not mq:
            continue
        items = sync_quirks_to_members(list(mq.items()))
        for item in items:
            item["group_id"] = gid
            all_synced[item["uid"]] = item
    return {
        "ok": True,
        "synced_members": len(all_synced),
        "details": list(all_synced.values()),
    }


def update_profile(
    group_id: int | str,
    vibe: str | None = None,
    jokes: list[tuple[str, str]] | None = None,
    topics: list[str] | None = None,
    quirks: list[tuple[str, str]] | None = None,
    through_ts: float | None = None,
) -> dict:
    """
    增量更新某群的语境直觉档案。
    注意：群内暗语严格保存在本群档案中，不同步到全局 hot_memes.json，避免跨群串味与双重注入。
    """
    _ensure_dirs()
    gid = int(group_id)
    with _IO_LOCK:
        prof = load_profile(gid)
        today = datetime.datetime.now().strftime("%Y-%m-%d")

        if vibe is not None and vibe.strip():
            prof["vibe"] = vibe.strip()[:120]

        if jokes:
            existing = {
                str(item.get("term", "")).strip().lower(): item
                for item in prof.get("inside_jokes", [])
                if isinstance(item, dict) and item.get("term")
            }
            for term, meaning in jokes:
                t = term.strip()
                m = meaning.strip()
                if not t or not m:
                    continue
                existing[t.lower()] = {"term": t[:24], "meaning": m[:90], "updated_at": today}
            prof["inside_jokes"] = sorted(
                existing.values(),
                key=lambda x: str(x.get("updated_at", "")),
            )[-20:]

        if topics:
            cur_topics = [
                item for item in prof.get("recent_topics", [])
                if isinstance(item, dict) and item.get("text")
            ]
            seen = {str(x.get("text", "")).strip() for x in cur_topics}
            for tp in topics:
                s = tp.strip()[:80]
                if s and s not in seen:
                    cur_topics.append({"text": s, "updated_at": today})
                    seen.add(s)
            prof["recent_topics"] = cur_topics[-8:]

        expanded_quirks = _expand_quirk_entries(quirks) if quirks else []
        if expanded_quirks:
            mq = prof.get("member_quirks") if isinstance(prof.get("member_quirks"), dict) else {}
            for who, desc in expanded_quirks:
                w = who.strip()[:32]
                d = desc.strip()[:80]
                if w and d:
                    mq[w] = d
            if len(mq) > 25:
                keys = list(mq.keys())[-25:]
                mq = {k: mq[k] for k in keys}
            prof["member_quirks"] = mq

        prof["updated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        _save_json(_profile_path(gid), prof)

        # 同步将新提炼的群友印象写回 group_members.json（手账数据源）
        if expanded_quirks:
            sync_quirks_to_members(expanded_quirks)

        # 精确推进复盘水位线：优先用本次复盘最后一条消息时间戳，避免漏掉复盘期间新到的群消息
        st = _load_json(STATE_FILE, {})
        g_st = st.setdefault(str(gid), {})
        prev_rev = float(g_st.get("last_reviewed_ts", 0.0))
        if through_ts is not None and through_ts > 0:
            new_rev = max(prev_rev, float(through_ts))
        else:
            rows = load_corpus(gid, limit=1)
            new_rev = max(prev_rev, float(rows[-1].get("ts", time.time())) if rows else time.time())
        g_st["last_reviewed_ts"] = new_rev
        g_st["last_reviewed_at"] = prof["updated_at"]
        _save_json(STATE_FILE, st)
        return prof


def build_group_context_hint(
    group_id: int | str | None,
    current_text: str = "",
    sender_name: str = "",
    sender_uid: int | str | None = None,
    skip_member_quirk: bool = False,
    session_id: str = "",
) -> str:
    """
    <1ms 毫秒级按需语境注入（省流去重版）：
    - 始终注入本群专属发言风格与命中的本群暗语；
    - 静态群氛围/近期热聊在同一会话内按 12 轮节流刷新（或档案更新时立刻刷新），避免每轮重复塞 200+ 字；
    - 若外层已注入群友印象则跳过重复的发言群友特点。
    """
    if not group_id:
        return ""
    try:
        gid = int(group_id)
        prof = load_profile(gid)
    except Exception:
        return ""

    lines: list[str] = []
    style_rules = prof.get("style_rules") or []
    if isinstance(style_rules, str) and style_rules.strip():
        style_rules = [style_rules.strip()]
    style_rules = [str(r).strip() for r in style_rules if str(r).strip()]
    if style_rules:
        lines.append(f"- 本群风格：{'；'.join(style_rules)}")

    low_txt = (current_text or "").lower()
    matched_jokes: list[str] = []
    if low_txt:
        for jk in prof.get("inside_jokes") or []:
            term = str(jk.get("term") or "").strip()
            meaning = str(jk.get("meaning") or "").strip()
            if term and meaning and term.lower() in low_txt:
                matched_jokes.append(f"「{term}」={meaning}")
    if matched_jokes:
        lines.append(f"- 群内暗语：{'；'.join(matched_jokes[:3])}")

    # 静态背景（群氛围 + 近期热聊）同会话内仅首轮及每 12 轮（或档案有更新时）注入，大幅省额度
    include_static = True
    if session_id:
        skey = (gid, str(session_id))
        updated_at = str(prof.get("updated_at") or "")
        with _IO_LOCK:
            prev = _SESSION_STATIC_HINT_STATE.get(skey)
            if prev is None or prev[1] != updated_at:
                _SESSION_STATIC_HINT_STATE[skey] = (1, updated_at)
                include_static = True
            else:
                turn_n = prev[0] + 1
                _SESSION_STATIC_HINT_STATE[skey] = (turn_n, updated_at)
                include_static = (turn_n % 12 == 1)
            if len(_SESSION_STATIC_HINT_STATE) > 64:
                _SESSION_STATIC_HINT_STATE.pop(next(iter(_SESSION_STATIC_HINT_STATE)), None)

    if include_static:
        vibe = (prof.get("vibe") or "").strip()
        if vibe:
            lines.append(f"- 群氛围：{vibe}")
        recent_tps = [
            str(x.get("text") or "").strip()
            for x in (prof.get("recent_topics") or [])[-2:]
            if isinstance(x, dict)
        ]
        recent_tps = [t for t in recent_tps if t]
        if recent_tps:
            lines.append(f"- 近期热聊：{' / '.join(recent_tps)}")

    # 仅在外层未注入该群友印象时才补发言人特点，杜绝重复注入
    if not skip_member_quirk:
        mq = prof.get("member_quirks") or {}
        quirk_hit = ""
        uid_str = str(sender_uid) if sender_uid else ""
        if uid_str and uid_str in mq:
            quirk_hit = f"{sender_name or uid_str}：{mq[uid_str]}"
        elif sender_name and sender_name in mq:
            quirk_hit = f"{sender_name}：{mq[sender_name]}"
        elif sender_name:
            for k, v in mq.items():
                if len(k) >= 2 and (k in sender_name or sender_name in k):
                    quirk_hit = f"{sender_name}：{v}"
                    break
        if quirk_hit:
            lines.append(f"- 发言特点：{quirk_hit}")

    if not lines:
        return ""
    return "【本群语境】\n" + "\n".join(lines)


def format_digest(group_id: int | str, since_ts: float = 0.0, limit: int = 80) -> tuple[str, int, float]:
    rows = load_corpus(group_id, since_ts=since_ts, limit=limit)
    if not rows:
        return "", 0, since_ts
    lines: list[str] = []
    max_ts = since_ts
    for r in rows:
        ts_val = float(r.get("ts", 0))
        if ts_val > max_ts:
            max_ts = ts_val
        t_str = datetime.datetime.fromtimestamp(ts_val).strftime("%m-%d %H:%M")
        lines.append(f"[{t_str}] {r.get('name', '?')}(QQ:{r.get('uid', '')}): {r.get('text', '')}")
    return "\n".join(lines), len(rows), max_ts


def _fetch_onebot_group_ids() -> list[int]:
    cfg = _load_json(ACTIVE_BRAIN_FILE, {})
    onebot_api = str(xc.onebot_url(cfg)).rstrip("/")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(
            f"{onebot_api}/get_group_list",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=5) as resp:
            j = json.loads(resp.read().decode("utf-8", errors="replace"))
        return [int(g["group_id"]) for g in (j.get("data") or []) if g.get("group_id")]
    except Exception:
        return []


def _list_known_groups(include_onebot: bool = False) -> list[int]:
    gids: set[int] = set()
    rc = _load_json(RANDOM_GROUPS_FILE, {})
    if isinstance(rc, dict):
        for k in rc:
            try:
                gids.add(int(k))
            except Exception:
                pass
    if os.path.isdir(CORPUS_DIR):
        for fn in os.listdir(CORPUS_DIR):
            if fn.endswith(".jsonl"):
                try:
                    gids.add(int(fn[:-6]))
                except Exception:
                    pass
    if include_onebot:
        for g in _fetch_onebot_group_ids():
            gids.add(g)
    return sorted(gids)


def maybe_trigger_review(now: datetime.datetime | None = None) -> bool:
    """
    由 xinghui_qq_bot.watch_life_rhythm() 定期调用（每 5 分钟轮询一次）：
    - 条件 A：某群自上次复盘后攒满 >= 45 条新消息，且距上次复盘 >= 6 小时
    - 条件 B：每晚 22:20~23:05 复盘窗口，且某群今日有 >= 15 条未复盘新消息
    满足即通过 daily_routine 轻量会话唤醒星辉本人做一次群聊复盘消化。
    """
    dt = now or datetime.datetime.now()
    hhmm = dt.hour * 100 + dt.minute
    in_nightly_window = 2220 <= hhmm <= 2305
    now_ts = dt.timestamp()

    st = _load_json(STATE_FILE, {})
    for gid in _list_known_groups(include_onebot=False):
        g_st = st.get(str(gid)) or {}
        last_rev = float(g_st.get("last_reviewed_ts", 0.0))
        last_trig = float(g_st.get("last_triggered_ts", 0.0))
        if now_ts - last_trig < 5400.0:
            continue

        digest_text, count, max_ts = format_digest(gid, since_ts=last_rev, limit=60)
        cond_a = (count >= MIN_NEW_MSGS_FOR_REVIEW) and (now_ts - last_rev >= REVIEW_COOLDOWN_SEC)
        cond_b = in_nightly_window and (count >= NIGHTLY_MIN_NEW_MSGS) and (now_ts - last_rev >= 3600.0)
        if not (cond_a or cond_b):
            continue

        st.setdefault(str(gid), {})["last_triggered_ts"] = now_ts
        _save_json(STATE_FILE, st)

        try:
            from brain_wakeup import wake_xinghui
            old_prof = load_profile(gid)
            old_vibe = old_prof.get("vibe") or "（暂无）"
            prompt = (
                f"【星辉群聊自主复盘 · 群 {gid}（新增 {count} 条对话）】\n"
                f"主人希望你通过复盘群聊记录摸透大家平时聊啥、群内暗语和群友脾气，下次水群能更自然地「随机应变」（绝不是背台词抄模板！）。\n"
                f"当前已有群氛围印象：{old_vibe}\n\n"
                f"以下是近期未复盘的群聊片段：\n{digest_text}\n\n"
                f"请你用自己的脑子提炼真正有用的「语境情报」（没有新发现的维度可以不填，严禁记录任何真实姓名/手机号/隐私）：\n"
                f"1. 群氛围与聊天节奏（1句）\n"
                f"2. 新冒出来的群内暗语/缩写/内部梗（格式：词=含义）\n"
                f"3. 最近大家热聊的 1~2 条事件线索\n"
                f"4. 活跃群友的说话脾气或喜好（格式：QQ号=特点 或 昵称=特点）\n\n"
                f"请直接运行命令落盘保存（无需在群里发声）：\n"
                f"python \"{xc.CODE}/group_learner.py\" save {gid} "
                f"--through-ts {max_ts:.2f} "
                f"--vibe \"一句话群氛围\" --joke \"暗语=含义\" --topic \"近期热聊线索\" --quirk \"QQ号或昵称=特点\""
            )
            ok, _ = wake_xinghui(prompt, route_key="daily_routine", title_hint="星辉日常")
            if ok:
                print(f"[群聊自学习] 已触发群 {gid} 复盘（新增 {count} 条）")
                return True
        except Exception as exc:
            print(f"[群聊自学习异常] {exc}")
    return False


def bootstrap_from_onebot(group_id: int | str | None = None, count: int = 80) -> dict[int, int]:
    """从本地 OneBot 接口一次性冷启动拉取全部（或指定）群的历史消息写入语料库。"""
    cfg = _load_json(ACTIVE_BRAIN_FILE, {})
    onebot_api = str(xc.onebot_url(cfg)).rstrip("/")
    bot_qq = int(cfg.get("bot_qq", 0))
    gids = [int(group_id)] if group_id else _list_known_groups(include_onebot=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    results: dict[int, int] = {}

    for gid in gids:
        existing_mids = {str(r.get("mid")) for r in load_corpus(gid, limit=MAX_CORPUS_LINES) if r.get("mid")}
        req_body = json.dumps({"group_id": gid, "count": count}).encode("utf-8")
        req = urllib.request.Request(
            f"{onebot_api}/get_group_msg_history",
            data=req_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        added = 0
        try:
            with opener.open(req, timeout=8) as resp:
                j = json.loads(resp.read().decode("utf-8", errors="replace"))
            msgs = (j.get("data") or {}).get("messages") or []
            for m in msgs:
                uid = int(m.get("user_id") or 0)
                if not uid or uid == bot_qq:
                    continue
                mid = str(m.get("message_id") or "")
                if mid and mid in existing_mids:
                    continue
                sender = m.get("sender") or {}
                name = sender.get("card") or sender.get("nickname") or str(uid)
                raw_msg = m.get("message") if m.get("message") is not None else m.get("raw_message", "")
                ts = float(m.get("time") or time.time())
                if record_group_message(gid, uid, name, raw_msg, msg_id=mid, ts=ts):
                    added += 1
                    if mid:
                        existing_mids.add(mid)
        except Exception as exc:
            print(f"[bootstrap] 群 {gid} 拉取失败: {exc}")
        results[gid] = added
    return results


def main():
    parser = argparse.ArgumentParser(description="星辉群聊自进化学习模块")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_boot = sub.add_parser("bootstrap", help="从 OneBot 冷启动拉取群历史消息")
    p_boot.add_argument("group_id", nargs="?", default=None)
    p_boot.add_argument("--count", type=int, default=80)

    p_dig = sub.add_parser("digest", help="查看某群近期对话摘要")
    p_dig.add_argument("group_id", type=int)
    p_dig.add_argument("--limit", type=int, default=80)

    p_save = sub.add_parser("save", help="保存复盘提炼出的群语境档案")
    p_save.add_argument("group_id", type=int)
    p_save.add_argument("--vibe", default=None, help="一句话群氛围/节奏")
    p_save.add_argument("--joke", action="append", default=[], help="群内暗语，格式：词=含义（可多次传）")
    p_save.add_argument("--topic", action="append", default=[], help="近期热聊线索（可多次传）")
    p_save.add_argument("--quirk", action="append", default=[], help="群友说话特点，格式：QQ或昵称=特点（可多次传）")
    p_save.add_argument("--through-ts", type=float, default=None, help="本次复盘覆盖到的最新消息时间戳")

    p_ins = sub.add_parser("inspect", help="查看当前学到的群语境档案")
    p_ins.add_argument("group_id", nargs="?", default=None)

    sub.add_parser("sync-impressions", help="将所有群语境档案中的群友印象回填同步到手账")

    args = parser.parse_args()
    if args.cmd == "bootstrap":
        res = bootstrap_from_onebot(args.group_id, count=args.count)
        print(json.dumps(res, ensure_ascii=False))
    elif args.cmd == "digest":
        txt, cnt, max_ts = format_digest(args.group_id, limit=args.limit)
        print(f"=== 群 {args.group_id} 最近 {cnt} 条 (max_ts={max_ts:.2f}) ===\n{txt}")
    elif args.cmd == "save":
        jokes = []
        for item in args.joke:
            if "=" in item:
                k, v = item.split("=", 1)
                jokes.append((k, v))
        quirks = []
        for item in args.quirk:
            if "=" in item:
                k, v = item.split("=", 1)
                quirks.append((k, v))
        prof = update_profile(
            args.group_id,
            vibe=args.vibe,
            jokes=jokes,
            topics=args.topic,
            quirks=quirks,
            through_ts=args.through_ts,
        )
        print(f"PROFILE_SAVED: {args.group_id}")
        print(json.dumps(prof, ensure_ascii=False, indent=2))
    elif args.cmd == "inspect":
        gids = [int(args.group_id)] if args.group_id else _list_known_groups(include_onebot=False)
        for gid in gids:
            print(f"--- 群 {gid} ---")
            print(json.dumps(load_profile(gid), ensure_ascii=False, indent=2))
    elif args.cmd == "sync-impressions":
        res = sync_all_profiles_to_members()
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
