# -*- coding: utf-8 -*-
r"""
星辉专属 · self-memory 前置记忆自动注入钩子 (Pre-Invocation Hook v2)
- 0 外部依赖，0 网络代理开销，纯本地 SQLite 只读毫秒级检索
- 会话级去重：同一 conversationId 下相同 lastUserInput 仅首次注入，已注入 doc_id 不再复读
- 硬隔离防串台：严格按 scope 白名单与来源过滤，彻底阻断其他 AI / 无关项目记忆强行注入
- 宁缺毋滥：纯短回复、系统续接模板或低相关性匹配直接返回空，0 额外 Token 消耗
"""

import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import xh_config as xc
import hashlib
import json
import os
import re
import sqlite3
import sys
import time

if sys.platform == "win32":
    try:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DB_PATH = str(xc.MEMORY / "selfmem.db")
STATE_PATH = str(xc.ROOT / "data/pre_hook_state.json")

# 允许星辉读取的 scope 白名单前缀（彻底物理隔绝其他 AI / 无关项目）
ALLOWED_SCOPE_EXACT = {
    "global",
    "owner:shared",
    "agent:xinghui",
    "project:preferences",
    "project:xinghui",
}
ALLOWED_SCOPE_PREFIXES = (
    "agent:xinghui",
    "owner:",
)
# 明确禁止注入的其他 AI / 外部项目关键词（防其他 AI 记忆强行污染）
BLOCKED_TAG_TOKENS = ("agent:xiyue", "other-ai", "dsh-only", "quant-only", "external-ai")
BLOCKED_TITLE_PATTERNS = re.compile(
    r"(鲸鱼娘|顶班|汐月专属|星瑞量化|DeepSeek娘|MEMPROBE_|api_painter|gpt-image)",
    re.I,
)
# 系统模板/闲聊短句，跳过检索省额度
SKIP_INPUT_PATTERNS = re.compile(
    r"^(【星辉主控真身自动压缩无缝续接】|主控已自动压缩续接就绪|好|好的|嗯|嗯嗯|哦|行|ok|收到|\.\.\.|？+|\?+)$",
    re.I,
)

STOP_WORDS = {
    "请问", "帮我", "一下", "怎么", "什么", "为什么", "这个", "那个", "现在",
    "今天", "明天", "昨天", "你好", "星辉", "主人", "我们", "你们", "他们",
    "可以", "没有", "不是", "就是", "还是", "觉得", "认为", "一下下", "这样",
    "那样", "已经", "开始", "完成", "需要", "应该", "如果", "因为", "所以",
}


def _scope_allowed(scope: str | None) -> bool:
    s = (scope or "").strip().lower()
    if not s:
        return False
    if s in ALLOWED_SCOPE_EXACT:
        return True
    return any(s.startswith(p) for p in ALLOWED_SCOPE_PREFIXES)


def _doc_allowed(title: str, summary: str, scope: str | None, tags: str | None) -> bool:
    if not _scope_allowed(scope):
        return False
    t_str = (tags or "").lower()
    if any(tok in t_str for tok in BLOCKED_TAG_TOKENS):
        return False
    if BLOCKED_TITLE_PATTERNS.search(title or ""):
        return False
    return True


def _load_state() -> dict:
    try:
        if os.path.exists(STATE_PATH):
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {"sessions": {}}


def _save_state(state: dict) -> None:
    try:
        sessions = state.get("sessions") or {}
        now = time.time()
        # 清理超过 24 小时的旧会话缓存，保持文件轻量
        pruned = {
            k: v for k, v in sessions.items()
            if isinstance(v, dict) and (now - float(v.get("ts", 0))) < 86400
        }
        state["sessions"] = pruned
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, STATE_PATH)
    except Exception:
        pass


def extract_keywords(text: str) -> list[str]:
    if not text:
        return []
    # 只取最后 300 字，防止长上下文把旧模板词带进去
    snippet = text.strip()[-300:]
    # 先用常见虚词/助词做分隔，方便切出自然中文短词
    cleaned = re.sub(
        r"(请问|帮我|一下|怎么|什么|为什么|这个|那个|现在|今天|明天|昨天|你好|星辉|主人|以后|不要|不能|可以|没有|不是|就是|还是|觉得|认为|一直|经常|大家|我们|你们|他们|的|了|吗|呢|吧|啊|呀|哦|嗯|啦|带|把|给|在|和|与|或|跟|用|走|做|发|看|说|写)",
        " ",
        snippet,
    )
    cleaned = re.sub(r"[，。！？、；：“”‘’（）()\[\]【】\s]+", " ", cleaned)
    en_words = re.findall(r"[A-Za-z][A-Za-z0-9_\-\.]{2,}", cleaned)
    zh_chunks = re.findall(r"[\u4e00-\u9fa5]{2,}", cleaned)

    candidates: list[str] = []
    for w in en_words:
        w_str = w.strip()
        if len(w_str) >= 2 and w_str not in STOP_WORDS and w_str not in candidates:
            candidates.append(w_str)
    for chunk in zh_chunks:
        if len(chunk) <= 4:
            if chunk not in STOP_WORDS and chunk not in candidates:
                candidates.append(chunk)
        else:
            # 长片段切 2 字核心词（步长 2，兼顾首尾）
            for i in range(0, len(chunk) - 1, 2):
                sub = chunk[i : i + 2]
                if len(sub) == 2 and sub not in STOP_WORDS and sub not in candidates:
                    candidates.append(sub)
    return candidates[:6]


def query_relevant_memories(
    user_input: str,
    already_injected_ids: set[str],
    max_items: int = 3,
) -> list[dict]:
    if not os.path.exists(DB_PATH):
        return []

    kws = extract_keywords(user_input)
    if not kws:
        return []

    scored: dict[str, dict] = {}
    try:
        uri = f"file:{DB_PATH}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=0.8)
        cursor = conn.cursor()

        # 1. FTS5 全文检索（仅查 active 且未在本会话注入过的文档）
        for kw in kws:
            try:
                cursor.execute(
                    """
                    SELECT d.id, d.title, d.summary, d.importance, d.memory_layer, d.scope, d.tags, d.mtime
                    FROM fts f
                    JOIN docs d ON f.rowid = d.rowid
                    WHERE fts MATCH ? AND COALESCE(d.status, 'active') = 'active'
                    ORDER BY d.importance DESC, d.mtime DESC
                    LIMIT 8
                    """,
                    (f'"{kw}"',),
                )
                for row in cursor.fetchall():
                    doc_id, title, summary, imp, layer, scope, tags, mtime = row
                    if doc_id in already_injected_ids:
                        continue
                    if not _doc_allowed(title, summary, scope, tags):
                        continue
                    entry = scored.setdefault(
                        doc_id,
                        {
                            "id": doc_id,
                            "title": title or "",
                            "summary": summary or "",
                            "importance": float(imp or 0),
                            "layer": layer or "",
                            "scope": scope or "",
                            "mtime": float(mtime or 0),
                            "hits": 0,
                        },
                    )
                    entry["hits"] += 2 if kw.lower() in (title or "").lower() else 1
            except Exception:
                pass

        # 2. 若命中不足，补充标题/摘要子串匹配
        if len(scored) < max_items:
            for kw in kws[:4]:
                cursor.execute(
                    """
                    SELECT id, title, summary, importance, memory_layer, scope, tags, mtime
                    FROM docs
                    WHERE (title LIKE ? OR summary LIKE ?)
                      AND COALESCE(status, 'active') = 'active'
                    ORDER BY importance DESC, mtime DESC
                    LIMIT 6
                    """,
                    (f"%{kw}%", f"%{kw}%"),
                )
                for row in cursor.fetchall():
                    doc_id, title, summary, imp, layer, scope, tags, mtime = row
                    if doc_id in already_injected_ids:
                        continue
                    if not _doc_allowed(title, summary, scope, tags):
                        continue
                    entry = scored.setdefault(
                        doc_id,
                        {
                            "id": doc_id,
                            "title": title or "",
                            "summary": summary or "",
                            "importance": float(imp or 0),
                            "layer": layer or "",
                            "scope": scope or "",
                            "mtime": float(mtime or 0),
                            "hits": 0,
                        },
                    )
                    entry["hits"] += 2 if kw.lower() in (title or "").lower() else 1

        conn.close()
    except Exception:
        return []

    # 相关性门槛：若关键词 >= 2 个，至少命中 2 分（标题命中或命中 2 个关键词），宁缺毋滥
    min_hits = 2 if len(kws) >= 2 else 1
    filtered = [v for v in scored.values() if v["hits"] >= min_hits]
    filtered.sort(key=lambda x: (x["hits"], x["importance"], x["mtime"]), reverse=True)
    return filtered[:max_items]


def query_recent_events(already_injected_ids: set[str], limit: int = 2) -> list[tuple[str, str]]:
    """查询最近 10 分钟内新增/更新的有效记忆（跳过失效噪音与非白名单 scope）。"""
    if not os.path.exists(DB_PATH):
        return []
    events: list[tuple[str, str]] = []
    seen_doc_ids = set(already_injected_ids)
    try:
        uri = f"file:{DB_PATH}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=0.8)
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT e.doc_id, e.operation, d.title, d.summary, d.scope, d.tags, d.status
            FROM memory_events e
            JOIN docs d ON e.doc_id = d.id
            WHERE e.changed_at >= strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-10 minutes')
              AND COALESCE(e.operation, '') != 'invalidate'
              AND COALESCE(d.status, 'active') = 'active'
            ORDER BY e.seq DESC
            LIMIT 10
            """
        )
        for row in cursor.fetchall():
            doc_id, op, title, summary, scope, tags, _ = row
            if doc_id in seen_doc_ids:
                continue
            if not _doc_allowed(title, summary, scope, tags):
                continue
            seen_doc_ids.add(doc_id)
            if title or summary:
                events.append((doc_id, f"[{op.upper()}] {title or doc_id}: {(summary or '')[:80]}"))
            if len(events) >= limit:
                break
        conn.close()
    except Exception:
        pass
    return events


def main():
    try:
        raw_input = sys.stdin.read()
        if not raw_input.strip():
            print(json.dumps({"injectSteps": []}))
            return

        payload = json.loads(raw_input)
        user_text = (payload.get("lastUserInput") or "").strip()
        if not user_text or len(user_text) < 2 or SKIP_INPUT_PATTERNS.match(user_text):
            print(json.dumps({"injectSteps": []}))
            return
        # 压缩续接模板 / 记忆蒸馏专用通道直接跳过（避免注入无关记忆与浪费额度）
        if user_text.startswith("【星辉主控真身自动压缩无缝续接】") or user_text.startswith("【星辉记忆蒸馏专用"):
            print(json.dumps({"injectSteps": []}))
            return

        conv_id = str(
            payload.get("conversationId")
            or payload.get("sessionId")
            or payload.get("cascadeId")
            or "default"
        )
        input_sig = hashlib.sha1(user_text.encode("utf-8", errors="ignore")).hexdigest()

        state = _load_state()
        sess = state.setdefault("sessions", {}).setdefault(
            conv_id, {"last_sig": "", "doc_ids": [], "ts": 0.0}
        )

        # 会话级去重：同一 conversationId + 相同的 lastUserInput 绝不二次复读（省 Token 核心）
        if sess.get("last_sig") == input_sig:
            print(json.dumps({"injectSteps": []}))
            return

        already_ids = set(sess.get("doc_ids") or [])
        memories = query_relevant_memories(user_text, already_ids, max_items=3)
        recent_events = query_recent_events(already_ids, limit=2)

        # 无论有没有命中，先记录 last_sig，避免同轮多步工具调用反复查库
        sess["last_sig"] = input_sig
        sess["ts"] = time.time()

        if not memories and not recent_events:
            _save_state(state)
            print(json.dumps({"injectSteps": []}))
            return

        injected_lines = ["【self-memory 前置记忆 · 精准按需注入】"]
        new_ids: list[str] = []
        if memories:
            injected_lines.append("★ 相关长期记忆：")
            for m in memories:
                scope_tag = f"[{m['scope']}]" if m.get("scope") else ""
                injected_lines.append(f"- {scope_tag} {m['title']}: {m['summary'][:120]}")
                new_ids.append(m["id"])

        if recent_events:
            injected_lines.append("★ 最近 10 分钟新增记忆：")
            for doc_id, ev_text in recent_events:
                injected_lines.append(f"- {ev_text}")
                new_ids.append(doc_id)

        # 记录已注入 doc_id，同会话不再重复灌水（保留最近 120 条）
        merged_ids = list(dict.fromkeys((sess.get("doc_ids") or []) + new_ids))[-120:]
        sess["doc_ids"] = merged_ids
        _save_state(state)

        output = {
            "injectSteps": [
                {
                    "ephemeralMessage": "\n".join(injected_lines)
                }
            ]
        }
        print(json.dumps(output, ensure_ascii=False))
        sys.stdout.flush()
    except Exception:
        print(json.dumps({"injectSteps": []}))
        sys.stdout.flush()


if __name__ == "__main__":
    main()
