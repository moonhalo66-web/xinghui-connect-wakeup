"""
星辉本地 L1+L2 无损原话与事件档案馆 (SQLite WAL + FTS5 trigram + SHA-256 Blobs) & 反复读守卫 (chat_archive.py)
架构对齐 Hatchery《The Bitter Lesson for Agent Memory》+ Loomr 无损冷热分层：
- L2 无损冷存：
  1. messages : 永久保存每一句真实对话原话（按 route_key 物理隔离）
  2. events   : 永久保存工具调用/网页读取/文件收发/排障命令/换窗等原始事件
  3. blobs/   : 超长正文（>2000字）按 SHA-256 内容寻址外置落盘，天然去重且 DB 永不膨胀
- L1 高线索目录索引：
  1. l1_index : 换窗切片、每日自动目录、里程碑主题，直接携带 start_msg_id..end_msg_id 指针指向 L2
- FTS5 全文倒排索引：messages_fts / events_fts / l1_index_fts 均采用 trigram + SQLite Triggers 自动同步
- Tardigrade + Loomr 只读检索原语：
  1. describe : 查看三表结构、时间跨度、路由统计、blobs 与 FTS5 状态
  2. index    : 查看/检索 L1 高线索目录（支持 --sync-daily 零成本自动生成每日目录）
  3. search   : FTS5 + BM25 联合检索（支持 --scope all|messages|events|index）
  4. window   : 按消息 ID 一跳展开前后完整原始对话上下文
  5. range    : 按 L1 目录指针 (route_key, start_id, end_id) 一跳展开整段无损对话
  6. blob     : 按 SHA-256 前缀无损读取外置大正文
  7. query    : 物理只读模式 (?mode=ro + query_only=ON) 执行任意只读 SQL
"""

from __future__ import annotations

import xh_config as xc

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from collections import Counter
from datetime import datetime

BASE_DIR = str(xc.ROOT)
ARCHIVE_DB_PATH = os.path.join(BASE_DIR, "data", "chat_archive.db")
BLOBS_DIR = os.path.join(BASE_DIR, "data", "blobs")
BLOB_INLINE_LIMIT = 2000

# 仅在明显回溯旧事时自动触发冷回忆，避免日常闲聊被旧梗稀释注意力
RECALL_TRIGGER_RE = re.compile(
    r"(上次|之前|还记得|那次|那回|说过|提过|讲过|以前|前几天|前两天|昨天|昨晚|上周|上个月|聊过|答应|约定|翻旧账|记得吗|忘了吗)"
)

_STOPWORDS = {
    "上次", "之前", "还记得", "记得", "那次", "那回", "说过", "提过", "讲过", "以前",
    "前几天", "前两天", "昨天", "昨晚", "上周", "上个月", "聊过", "答应", "约定", "翻旧账",
    "记得吗", "忘了吗", "我们", "咱们", "你们", "他们", "自己", "什么", "怎么", "为什么",
    "那个", "这个", "东西", "事情", "时候", "一下", "一点", "就是", "不是", "可以", "没有",
    "但是", "不过", "然后", "因为", "所以", "如果", "虽然", "其实", "应该", "觉得", "感觉",
    "现在", "今天", "明天", "真的", "确实", "好像", "可能", "还是", "已经", "一直", "比较",
    "主人", "星辉", "哈哈", "哈哈哈", "哈哈哈哈", "嗯嗯", "好的", "好嘞", "收到",
}


def _ensure_fts(conn: sqlite3.Connection) -> None:
    """确保 messages / events / l1_index 三张表的 FTS5 trigram 虚拟表与实时同步触发器就绪。"""
    existed_msg = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'"
    ).fetchone()
    existed_evt = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events_fts'"
    ).fetchone()
    existed_idx = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='l1_index_fts'"
    ).fetchone()

    # 1) messages_fts
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            content,
            sender_name,
            route_key UNINDEXED,
            content='messages',
            content_rowid='id',
            tokenize='trigram'
        )
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, content, sender_name, route_key)
            VALUES (new.id, new.content, new.sender_name, new.route_key);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content, sender_name, route_key)
            VALUES ('delete', old.id, old.content, old.sender_name, old.route_key);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content, sender_name, route_key)
            VALUES ('delete', old.id, old.content, old.sender_name, old.route_key);
            INSERT INTO messages_fts(rowid, content, sender_name, route_key)
            VALUES (new.id, new.content, new.sender_name, new.route_key);
        END;
        """
    )

    # 2) events_fts
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
            title,
            summary,
            kind,
            route_key UNINDEXED,
            content='events',
            content_rowid='id',
            tokenize='trigram'
        )
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
            INSERT INTO events_fts(rowid, title, summary, kind, route_key)
            VALUES (new.id, new.title, new.summary, new.kind, new.route_key);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS events_ad AFTER DELETE ON events BEGIN
            INSERT INTO events_fts(events_fts, rowid, title, summary, kind, route_key)
            VALUES ('delete', old.id, old.title, old.summary, old.kind, old.route_key);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS events_au AFTER UPDATE ON events BEGIN
            INSERT INTO events_fts(events_fts, rowid, title, summary, kind, route_key)
            VALUES ('delete', old.id, old.title, old.summary, old.kind, old.route_key);
            INSERT INTO events_fts(rowid, title, summary, kind, route_key)
            VALUES (new.id, new.title, new.summary, new.kind, new.route_key);
        END;
        """
    )

    # 3) l1_index_fts
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS l1_index_fts USING fts5(
            title,
            summary,
            tags,
            route_key UNINDEXED,
            content='l1_index',
            content_rowid='id',
            tokenize='trigram'
        )
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS l1_index_ai AFTER INSERT ON l1_index BEGIN
            INSERT INTO l1_index_fts(rowid, title, summary, tags, route_key)
            VALUES (new.id, new.title, new.summary, new.tags, new.route_key);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS l1_index_ad AFTER DELETE ON l1_index BEGIN
            INSERT INTO l1_index_fts(l1_index_fts, rowid, title, summary, tags, route_key)
            VALUES ('delete', old.id, old.title, old.summary, old.tags, old.route_key);
        END;
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS l1_index_au AFTER UPDATE ON l1_index BEGIN
            INSERT INTO l1_index_fts(l1_index_fts, rowid, title, summary, tags, route_key)
            VALUES ('delete', old.id, old.title, old.summary, old.tags, old.route_key);
            INSERT INTO l1_index_fts(rowid, title, summary, tags, route_key)
            VALUES (new.id, new.title, new.summary, new.tags, new.route_key);
        END;
        """
    )

    rebuilt = False
    if not existed_msg:
        conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
        rebuilt = True
    if not existed_evt:
        conn.execute("INSERT INTO events_fts(events_fts) VALUES('rebuild')")
        rebuilt = True
    if not existed_idx:
        conn.execute("INSERT INTO l1_index_fts(l1_index_fts) VALUES('rebuild')")
        rebuilt = True
    if rebuilt:
        conn.commit()


def _get_conn(readonly: bool = False) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(ARCHIVE_DB_PATH), exist_ok=True)
    if readonly:
        if not os.path.exists(ARCHIVE_DB_PATH):
            # 首次尚无库文件时先初始化一次
            init_c = _get_conn(readonly=False)
            init_c.close()
        uri = f"file:{ARCHIVE_DB_PATH}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    conn = sqlite3.connect(ARCHIVE_DB_PATH, timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            date_str TEXT NOT NULL,
            route_key TEXT NOT NULL,
            sender_id TEXT DEFAULT '',
            sender_name TEXT DEFAULT '',
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            msg_id TEXT DEFAULT ''
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_route_ts ON messages(route_key, ts DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_route_role_ts ON messages(route_key, role, ts DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_route_msgid ON messages(route_key, msg_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_date_str ON messages(date_str)")

    # L2 工具与动作事件表
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            date_str TEXT NOT NULL,
            route_key TEXT DEFAULT '',
            kind TEXT NOT NULL,
            title TEXT DEFAULT '',
            summary TEXT NOT NULL,
            blob_sha256 TEXT DEFAULT '',
            meta_json TEXT DEFAULT '{}'
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_kind_ts ON events(kind, ts DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_route_ts ON events(route_key, ts DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_blob ON events(blob_sha256)")

    # L1 高线索目录索引表（摘要只当目录指针，指向 L2 start_msg_id..end_msg_id）
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS l1_index (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            date_str TEXT NOT NULL,
            route_key TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL,
            start_msg_id INTEGER DEFAULT 0,
            end_msg_id INTEGER DEFAULT 0,
            msg_count INTEGER DEFAULT 0,
            tags TEXT DEFAULT ''
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_l1_route_ts ON l1_index(route_key, ts DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_l1_kind_date ON l1_index(kind, date_str DESC)")

    _ensure_fts(conn)
    return conn


def rebuild_fts() -> dict:
    """手动重建三张表的 FTS5 全文索引并返回各表索引条数。"""
    conn = _get_conn(readonly=False)
    try:
        conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
        conn.execute("INSERT INTO events_fts(events_fts) VALUES('rebuild')")
        conn.execute("INSERT INTO l1_index_fts(l1_index_fts) VALUES('rebuild')")
        conn.commit()
        return {
            "messages": int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]),
            "events": int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]),
            "l1_index": int(conn.execute("SELECT COUNT(*) FROM l1_index").fetchone()[0]),
        }
    finally:
        conn.close()


def store_blob(text: str) -> str:
    """内容寻址外置存储超长正文到 data/blobs/<sha[:2]>/<sha>.txt，天然去重。"""
    raw = (text or "").encode("utf-8", errors="replace")
    sha = hashlib.sha256(raw).hexdigest()
    subdir = os.path.join(BLOBS_DIR, sha[:2])
    os.makedirs(subdir, exist_ok=True)
    path = os.path.join(subdir, f"{sha}.txt")
    if not os.path.exists(path):
        tmp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp_path, "wb") as f:
                f.write(raw)
            os.replace(tmp_path, path)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
    return sha


def read_blob(sha_prefix: str, offset: int = 0, limit: int = 8000) -> dict:
    """按完整或前缀 SHA-256 无损读取外置大对象内容。"""
    prefix = re.sub(r"[^0-9a-fA-F]", "", (sha_prefix or "").strip()).lower()
    if len(prefix) < 6:
        return {"found": False, "error": "sha256 前缀至少需要 6 位十六进制字符"}
    subdir = os.path.join(BLOBS_DIR, prefix[:2])
    if not os.path.isdir(subdir):
        return {"found": False, "error": f"未找到 blob: {prefix}"}
    matches = [fn for fn in os.listdir(subdir) if fn.startswith(prefix) and fn.endswith(".txt")]
    if not matches:
        return {"found": False, "error": f"未找到 blob: {prefix}"}
    if len(matches) > 1:
        return {"found": False, "error": f"前缀 {prefix} 命中多个 blob，请提供更长前缀", "matches": matches[:5]}
    full_sha = matches[0][:-4]
    path = os.path.join(subdir, matches[0])
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        full_text = f.read()
    total_len = len(full_text)
    start = max(0, int(offset))
    end = start + max(1, int(limit))
    chunk = full_text[start:end]
    return {
        "found": True,
        "sha256": full_sha,
        "path": path,
        "total_chars": total_len,
        "offset": start,
        "returned_chars": len(chunk),
        "truncated": end < total_len,
        "content": chunk,
    }


def archive_event(
    kind: str,
    title: str,
    content: str,
    route_key: str = "",
    meta: dict | None = None,
    ts: float | None = None,
) -> int:
    """
    将工具调用、网页读取、文件收发、排障命令、换窗等事件无损写入 L2 events 表。
    超过 BLOB_INLINE_LIMIT 字符的正文自动外置到 data/blobs/<sha256>，表中保留前 2000 字预览用于 FTS5。
    返回新插入的事件 ID（失败返回 0）。
    """
    k = (kind or "tool").strip()[:40]
    t = (title or "").strip()[:300]
    raw = str(content or "").strip()
    if not t and not raw:
        return 0
    now_ts = float(ts) if ts is not None else time.time()
    date_str = datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d %H:%M")
    rk = (route_key or "").strip()

    blob_sha = ""
    if len(raw) > BLOB_INLINE_LIMIT:
        try:
            blob_sha = store_blob(raw)
        except Exception:
            blob_sha = ""
        summary = raw[:BLOB_INLINE_LIMIT]
    else:
        summary = raw

    meta_str = "{}"
    if meta:
        try:
            meta_str = json.dumps(meta, ensure_ascii=False)
        except Exception:
            meta_str = "{}"

    try:
        conn = _get_conn(readonly=False)
        try:
            # 30 秒内同 kind+title+summary+blob 防重（避免内联事件因 blob_sha256 为空被误吞）
            dup = conn.execute(
                "SELECT id FROM events WHERE kind = ? AND title = ? AND summary = ? AND blob_sha256 = ? AND ABS(ts - ?) < 30 LIMIT 1",
                (k, t, summary, blob_sha, now_ts),
            ).fetchone()
            if dup:
                return int(dup[0])
            cur = conn.execute(
                "INSERT INTO events (ts, date_str, route_key, kind, title, summary, blob_sha256, meta_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (now_ts, date_str, rk, k, t, summary, blob_sha, meta_str),
            )
            conn.commit()
            return int(cur.lastrowid or 0)
        finally:
            conn.close()
    except Exception:
        return 0


def add_l1_index(
    route_key: str,
    kind: str,
    title: str,
    summary: str,
    start_msg_id: int = 0,
    end_msg_id: int = 0,
    msg_count: int = 0,
    tags: str = "",
    ts: float | None = None,
    date_str: str = "",
) -> int:
    """写入一条 L1 高线索目录索引，携带 L2 起止消息 ID 指针。"""
    rk = (route_key or "global").strip()
    k = (kind or "topic").strip()[:32]
    t = (title or "").strip()[:160]
    s = (summary or "").strip()[:1200]
    if not t or not s:
        return 0
    now_ts = float(ts) if ts is not None else time.time()
    dstr = (date_str or datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d %H:%M")).strip()
    try:
        conn = _get_conn(readonly=False)
        try:
            cur = conn.execute(
                "INSERT INTO l1_index (ts, date_str, route_key, kind, title, summary, start_msg_id, end_msg_id, msg_count, tags) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now_ts, dstr, rk, k, t, s, int(start_msg_id or 0), int(end_msg_id or 0), int(msg_count or 0), str(tags or "")),
            )
            conn.commit()
            return int(cur.lastrowid or 0)
        finally:
            conn.close()
    except Exception:
        return 0


def sync_daily_l1_index() -> int:
    """
    0-Token 自动目录生成器：
    按 (日期, route_key) 扫描 L2 messages 表，生成/刷新每日高线索目录指针 (kind='daily')，
    每条记录直接带 start_msg_id..end_msg_id，零 LLM 成本实现 L1 -> L2 一跳定位。
    """
    conn = _get_conn(readonly=False)
    updated = 0
    try:
        groups = conn.execute(
            """
            SELECT substr(date_str, 1, 10) AS day,
                   route_key,
                   MIN(id) AS start_id,
                   MAX(id) AS end_id,
                   COUNT(*) AS cnt,
                   MAX(ts) AS max_ts
            FROM messages
            GROUP BY day, route_key
            ORDER BY day ASC, route_key ASC
            """
        ).fetchall()

        for day, rk, start_id, end_id, cnt, max_ts in groups:
            existing = conn.execute(
                "SELECT id, end_msg_id, msg_count FROM l1_index WHERE kind='daily' AND date_str=? AND route_key=? LIMIT 1",
                (day, rk),
            ).fetchone()
            if existing and existing[1] == end_id and existing[2] == cnt:
                continue

            # 抽取当天该路由活跃发言人与代表性片段（0 LLM 成本）
            senders = conn.execute(
                """
                SELECT sender_name, COUNT(*) AS c
                FROM messages
                WHERE route_key=? AND id BETWEEN ? AND ? AND role='user' AND sender_name != ''
                GROUP BY sender_name ORDER BY c DESC LIMIT 5
                """,
                (rk, start_id, end_id),
            ).fetchall()
            sender_str = "、".join(f"{s}({c})" for s, c in senders) if senders else "星辉"

            samples = conn.execute(
                """
                SELECT sender_name, role, content
                FROM messages
                WHERE route_key=? AND id BETWEEN ? AND ? AND length(content) >= 6
                ORDER BY id ASC
                """,
                (rk, start_id, end_id),
            ).fetchall()
            picks = []
            if samples:
                idxs = sorted(set([0, len(samples) // 2, len(samples) - 1]))
                for idx in idxs:
                    sn, rl, ct = samples[idx]
                    who = "星辉" if rl == "assistant" else (sn or "对方")
                    picks.append(f"{who}: {ct[:55]}")
            title = f"{day} {rk} 日常目录 ({cnt}条)"
            summary = f"活跃: {sender_str} | 片段: " + " / ".join(picks) if picks else f"活跃: {sender_str}"
            tags = f"daily,{day},{rk}"

            if existing:
                conn.execute(
                    "UPDATE l1_index SET ts=?, title=?, summary=?, start_msg_id=?, end_msg_id=?, msg_count=?, tags=? WHERE id=?",
                    (float(max_ts), title, summary, int(start_id), int(end_id), int(cnt), tags, existing[0]),
                )
            else:
                conn.execute(
                    "INSERT INTO l1_index (ts, date_str, route_key, kind, title, summary, start_msg_id, end_msg_id, msg_count, tags) "
                    "VALUES (?, ?, ?, 'daily', ?, ?, ?, ?, ?, ?)",
                    (float(max_ts), day, rk, title, summary, int(start_id), int(end_id), int(cnt), tags),
                )
            updated += 1
        conn.commit()
        return updated
    finally:
        conn.close()


def _clean_content(text: str) -> str:
    if not text:
        return ""
    s = str(text).replace("|||", " / ").strip()
    s = re.sub(r"\s+", " ", s)
    return s


def archive_message(
    route_key: str,
    sender_name: str,
    content: str,
    role: str = "user",
    sender_id: str = "",
    msg_id: str = "",
    ts: float | None = None,
) -> bool:
    """将单条真实原话毫秒级写入冷档案馆（按 route_key 物理隔离，支持 msg_id 去重）。"""
    rk = (route_key or "").strip()
    clean = _clean_content(content)
    if not rk or not clean or clean in ("(空消息/纯媒体)", "[发送了图片/媒体]"):
        return False

    now_ts = float(ts) if ts is not None else time.time()
    date_str = datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d %H:%M")
    mid = str(msg_id or "").strip()

    try:
        conn = _get_conn()
        try:
            if mid:
                row = conn.execute(
                    "SELECT 1 FROM messages WHERE route_key = ? AND msg_id = ? LIMIT 1",
                    (rk, mid),
                ).fetchone()
                if row:
                    return False
            else:
                # 无 msg_id 时防 30 秒内完全同内容重复写入
                row = conn.execute(
                    "SELECT 1 FROM messages WHERE route_key = ? AND role = ? AND content = ? AND ABS(ts - ?) < 30 LIMIT 1",
                    (rk, role, clean, now_ts),
                ).fetchone()
                if row:
                    return False

            conn.execute(
                "INSERT INTO messages (ts, date_str, route_key, sender_id, sender_name, role, content, msg_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (now_ts, date_str, rk, str(sender_id or ""), str(sender_name or ""), role, clean, mid),
            )
            conn.commit()
            return True
        finally:
            conn.close()
    except Exception:
        return False


def archive_transcript_batch(route_key: str, records: list[dict]) -> int:
    """供 auto_compact 换窗时批量将旧会话原话冷归档，跳过已存在记录。"""
    if not route_key or not records:
        return 0
    inserted = 0
    try:
        conn = _get_conn()
        try:
            for rec in records:
                clean = _clean_content(rec.get("content", ""))
                if not clean or clean in ("(空消息/纯媒体)", "[发送了图片/媒体]"):
                    continue
                ts_val = float(rec.get("ts") or time.time())
                role = str(rec.get("role") or "user")
                sender = str(rec.get("sender_name") or ("星辉" if role == "assistant" else "对方"))
                mid = str(rec.get("msg_id") or "").strip()
                if mid:
                    exists = conn.execute(
                        "SELECT 1 FROM messages WHERE route_key = ? AND msg_id = ? LIMIT 1",
                        (route_key, mid),
                    ).fetchone()
                    if exists:
                        continue
                else:
                    exists = conn.execute(
                        "SELECT 1 FROM messages WHERE route_key = ? AND role = ? AND content = ? AND ABS(ts - ?) < 86400 LIMIT 1",
                        (route_key, role, clean, ts_val),
                    ).fetchone()
                    if exists:
                        continue
                date_str = datetime.fromtimestamp(ts_val).strftime("%Y-%m-%d %H:%M")
                conn.execute(
                    "INSERT INTO messages (ts, date_str, route_key, sender_id, sender_name, role, content, msg_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (ts_val, date_str, route_key, str(rec.get("sender_id") or ""), sender, role, clean, mid),
                )
                inserted += 1
            conn.commit()
        finally:
            conn.close()
    except Exception:
        return inserted
    return inserted


def _extract_keywords(query_text: str) -> list[str]:
    """从自然语言句子提取高信息量中文/英文关键词（过滤停用词和泛化词）。"""
    text = re.sub(r"\[[^\]]+\]", " ", query_text or "")
    # 英文/数字词 + 中文词块
    en_tokens = re.findall(r"[A-Za-z0-9_+#.-]{2,}", text)
    zh_chunks = re.findall(r"[\u4e00-\u9fff]{2,}", text)

    candidates: list[str] = []
    for tok in en_tokens:
        if tok.lower() not in _STOPWORDS and len(tok) >= 2:
            candidates.append(tok)

    for chunk in zh_chunks:
        cleaned = RECALL_TRIGGER_RE.sub(" ", chunk)
        for part in cleaned.split():
            if len(part) < 2:
                continue
            if part in _STOPWORDS:
                continue
            if len(part) <= 4:
                candidates.append(part)
            else:
                # 长中文短语同时拆 2~3 字窗口，保证能搜到核心实体词
                candidates.append(part[:4])
                for i in range(0, len(part) - 1):
                    w2 = part[i : i + 2]
                    if w2 not in _STOPWORDS:
                        candidates.append(w2)

    # 去重保序，优先保留较长、信息量更高的词
    seen = set()
    uniq = []
    for c in sorted(candidates, key=lambda x: (-len(x), candidates.index(x))):
        low = c.lower()
        if low not in seen and low not in _STOPWORDS:
            seen.add(low)
            uniq.append(c)
    return uniq[:6]


def _fts_quote(term: str) -> str:
    """安全包裹 FTS5 trigram 查询词，避免特殊标点触发语法错误。"""
    cleaned = (term or "").replace('"', '""').strip()
    return f'"{cleaned}"' if cleaned else ""


def _parse_query_terms(query_text: str) -> list[str]:
    """同时支持用户手工输入短语/空格分词以及自然语言长句的关键词提取。"""
    raw = (query_text or "").strip()
    if not raw:
        return []
    # 如果用户直接输入了简短搜索词（不含复杂长句），保留空格切分后的原始短词
    parts = [p.strip() for p in re.split(r"[\s,，;；]+", raw) if p.strip()]
    if parts and all(len(p) <= 12 for p in parts) and len(parts) <= 4:
        terms = list(dict.fromkeys(parts))
        # 对超长中文块也补充 _extract_keywords 的拆词以提高召回
        extra = _extract_keywords(raw)
        for e in extra:
            if e not in terms:
                terms.append(e)
        return terms[:8]
    return _extract_keywords(raw)


def fts_search(
    query_text: str,
    route_key: str = "",
    sender: str = "",
    since: str = "",
    until: str = "",
    limit: int = 8,
    exclude_recent_sec: float = 0.0,
    context_neighbors: int = 1,
    full_text: bool = False,
) -> list[dict]:
    """
    L2 无损日志混合检索（SQLite FTS5 trigram + BM25，短词自动回退 LIKE 补召回）。
    - route_key 为空时全局检索；传入时严格按 route_key 物理隔离。
    - 返回按综合相关度（BM25 + 词命中）与时间排序的命中记录及相邻原话上下文。
    """
    rk = (route_key or "").strip()
    sender_kw = (sender or "").strip()
    since_str = (since or "").strip()
    until_str = (until or "").strip()
    kws = _parse_query_terms(query_text)
    if not kws:
        return []

    cutoff_ts = time.time() - float(exclude_recent_sec) if exclude_recent_sec > 0 else float("inf")
    trigram_kws = [k for k in kws if len(k) >= 3]
    short_kws = [k for k in kws if len(k) < 3]

    try:
        # 先确保 FTS5 已初始化
        init_conn = _get_conn(readonly=False)
        init_conn.close()

        conn = _get_conn(readonly=True)
        try:
            # 候选集: rid -> (rid, rts, rdate, rroute, rsender, rrole, rcontent, bm25_val)
            candidates: dict[int, tuple] = {}

            # 1) FTS5 trigram 倒排检索 + BM25（针对 >= 3 字符的词）
            if trigram_kws:
                fts_expr = " OR ".join(_fts_quote(k) for k in trigram_kws if _fts_quote(k))
                if fts_expr:
                    where_parts = ["messages_fts MATCH ?"]
                    params: list = [fts_expr]
                    if rk:
                        where_parts.append("m.route_key = ?")
                        params.append(rk)
                    if sender_kw:
                        where_parts.append("(m.sender_name LIKE ? OR m.sender_id = ?)")
                        params.extend([f"%{sender_kw}%", sender_kw])
                    if since_str:
                        where_parts.append("m.date_str >= ?")
                        params.append(since_str)
                    if until_str:
                        where_parts.append("m.date_str <= ?")
                        params.append(until_str + (" 23:59" if len(until_str) == 10 else ""))
                    if exclude_recent_sec > 0:
                        where_parts.append("m.ts < ?")
                        params.append(cutoff_ts)

                    sql = (
                        "SELECT m.id, m.ts, m.date_str, m.route_key, m.sender_name, m.role, m.content, "
                        "bm25(messages_fts) AS rank "
                        "FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid "
                        f"WHERE {' AND '.join(where_parts)} "
                        "ORDER BY rank ASC, m.ts DESC LIMIT 120"
                    )
                    try:
                        for r in conn.execute(sql, params).fetchall():
                            candidates[r[0]] = r
                    except sqlite3.OperationalError:
                        pass

            # 2) 1~2 字符短词（中文常见双字词）或 FTS5 召回不足时，用 LIKE 精准补召回
            if short_kws or len(candidates) < limit:
                like_terms = short_kws if short_kws else kws
                like_clauses = " OR ".join(["content LIKE ?"] * len(like_terms))
                where_parts = [f"({like_clauses})"]
                params = [f"%{k}%" for k in like_terms]
                if rk:
                    where_parts.append("route_key = ?")
                    params.append(rk)
                if sender_kw:
                    where_parts.append("(sender_name LIKE ? OR sender_id = ?)")
                    params.extend([f"%{sender_kw}%", sender_kw])
                if since_str:
                    where_parts.append("date_str >= ?")
                    params.append(since_str)
                if until_str:
                    where_parts.append("date_str <= ?")
                    params.append(until_str + (" 23:59" if len(until_str) == 10 else ""))
                if exclude_recent_sec > 0:
                    where_parts.append("ts < ?")
                    params.append(cutoff_ts)

                sql = (
                    "SELECT id, ts, date_str, route_key, sender_name, role, content, 0.0 "
                    f"FROM messages WHERE {' AND '.join(where_parts)} "
                    "ORDER BY ts DESC LIMIT 100"
                )
                for r in conn.execute(sql, params).fetchall():
                    if r[0] not in candidates:
                        candidates[r[0]] = r

            if not candidates:
                return []

            scored = []
            for r in candidates.values():
                rid, rts, rdate, rroute, rsender, rrole, rcontent, rbm25 = r
                low_c = rcontent.lower()
                kw_score = 0.0
                hit_kws = []
                for k in kws:
                    if k.lower() in low_c:
                        kw_score += 1.5 if len(k) >= 3 else 1.0
                        hit_kws.append(k)
                # bm25 在 SQLite FTS5 里越小（越负）越相关，转成正向加分
                bm25_bonus = min(3.0, abs(float(rbm25)) * 0.25) if rbm25 and rbm25 < 0 else 0.0
                total_score = kw_score + bm25_bonus
                if total_score <= 0:
                    continue
                scored.append((total_score, float(rbm25 or 0.0), rts, rid, rdate, rroute, rsender, rrole, rcontent, hit_kws))

            scored.sort(key=lambda x: (-x[0], -x[2]))

            results = []
            used_ids = set()
            max_main = None if full_text else 200
            max_nb = None if full_text else 140

            for score, rbm25, rts, rid, rdate, rroute, rsender, rrole, rcontent, hit_kws in scored:
                if rid in used_ids:
                    continue
                if len(results) >= limit:
                    break

                ctx_lines = []
                if context_neighbors > 0:
                    prev_rows = conn.execute(
                        "SELECT id, sender_name, role, content FROM messages WHERE route_key = ? AND id < ? ORDER BY id DESC LIMIT ?",
                        (rroute, rid, context_neighbors),
                    ).fetchall()
                    next_rows = conn.execute(
                        "SELECT id, sender_name, role, content FROM messages WHERE route_key = ? AND id > ? ORDER BY id ASC LIMIT ?",
                        (rroute, rid, context_neighbors),
                    ).fetchall()
                    for pid, ps, pr, pc in reversed(prev_rows):
                        used_ids.add(pid)
                        ctx_lines.append(f"{'星辉' if pr == 'assistant' else ps}: {pc[:max_nb]}")
                    used_ids.add(rid)
                    ctx_lines.append(f"▶ {'星辉' if rrole == 'assistant' else rsender}: {rcontent[:max_main]}")
                    for nid, ns, nr, nc in next_rows:
                        used_ids.add(nid)
                        ctx_lines.append(f"{'星辉' if nr == 'assistant' else ns}: {nc[:max_nb]}")
                else:
                    used_ids.add(rid)
                    ctx_lines.append(f"{'星辉' if rrole == 'assistant' else rsender}: {rcontent[:max_main]}")

                results.append(
                    {
                        "id": rid,
                        "route_key": rroute,
                        "date": rdate,
                        "score": round(score, 2),
                        "bm25": round(rbm25, 3),
                        "hits": hit_kws,
                        "snippet": " | ".join(ctx_lines),
                    }
                )
            return results
        finally:
            conn.close()
    except Exception:
        return []


def search_archive(
    route_key: str,
    query_text: str,
    limit: int = 3,
    exclude_recent_sec: float = 0.0,
    context_neighbors: int = 1,
) -> list[dict]:
    """
    向后兼容接口：严格按 route_key 检索历史原话（绝不跨路由泄漏）。
    内部已升级为 FTS5 trigram + BM25 混合检索。
    """
    rk = (route_key or "").strip()
    if not rk:
        return []
    return fts_search(
        query_text=query_text,
        route_key=rk,
        limit=limit,
        exclude_recent_sec=exclude_recent_sec,
        context_neighbors=context_neighbors,
    )


def search_events(
    query_text: str,
    route_key: str = "",
    kind: str = "",
    since: str = "",
    until: str = "",
    limit: int = 8,
    full_text: bool = False,
) -> list[dict]:
    """L2 事件日志检索（FTS5 trigram + BM25，短词自动回退 LIKE 补召回）。"""
    rk = (route_key or "").strip()
    kd = (kind or "").strip()
    since_str = (since or "").strip()
    until_str = (until or "").strip()
    kws = _parse_query_terms(query_text)
    if not kws:
        return []

    trigram_kws = [k for k in kws if len(k) >= 3]
    short_kws = [k for k in kws if len(k) < 3]

    try:
        init_conn = _get_conn(readonly=False)
        init_conn.close()
        conn = _get_conn(readonly=True)
        try:
            candidates: dict[int, tuple] = {}
            if trigram_kws:
                fts_expr = " OR ".join(_fts_quote(k) for k in trigram_kws if _fts_quote(k))
                if fts_expr:
                    where_parts = ["events_fts MATCH ?"]
                    params: list = [fts_expr]
                    if rk:
                        where_parts.append("e.route_key = ?")
                        params.append(rk)
                    if kd:
                        where_parts.append("e.kind = ?")
                        params.append(kd)
                    if since_str:
                        where_parts.append("e.date_str >= ?")
                        params.append(since_str)
                    if until_str:
                        where_parts.append("e.date_str <= ?")
                        params.append(until_str + (" 23:59" if len(until_str) == 10 else ""))
                    sql = (
                        "SELECT e.id, e.ts, e.date_str, e.route_key, e.kind, e.title, e.summary, e.blob_sha256, "
                        "bm25(events_fts) AS rank "
                        "FROM events_fts JOIN events e ON e.id = events_fts.rowid "
                        f"WHERE {' AND '.join(where_parts)} "
                        "ORDER BY rank ASC, e.ts DESC LIMIT 80"
                    )
                    try:
                        for r in conn.execute(sql, params).fetchall():
                            candidates[r[0]] = r
                    except sqlite3.OperationalError:
                        pass

            if short_kws or len(candidates) < limit:
                like_terms = short_kws if short_kws else kws
                like_clauses = " OR ".join(["(title LIKE ? OR summary LIKE ?)"] * len(like_terms))
                where_parts = [f"({like_clauses})"]
                params = []
                for k in like_terms:
                    params.extend([f"%{k}%", f"%{k}%"])
                if rk:
                    where_parts.append("route_key = ?")
                    params.append(rk)
                if kd:
                    where_parts.append("kind = ?")
                    params.append(kd)
                if since_str:
                    where_parts.append("date_str >= ?")
                    params.append(since_str)
                if until_str:
                    where_parts.append("date_str <= ?")
                    params.append(until_str + (" 23:59" if len(until_str) == 10 else ""))
                sql = (
                    "SELECT id, ts, date_str, route_key, kind, title, summary, blob_sha256, 0.0 "
                    f"FROM events WHERE {' AND '.join(where_parts)} "
                    "ORDER BY ts DESC LIMIT 80"
                )
                for r in conn.execute(sql, params).fetchall():
                    if r[0] not in candidates:
                        candidates[r[0]] = r

            scored = []
            for r in candidates.values():
                eid, ets, edate, eroute, ekind, etitle, esummary, eblob, ebm25 = r
                hay = f"{etitle} {esummary}".lower()
                kw_score = sum(1.5 if len(k) >= 3 else 1.0 for k in kws if k.lower() in hay)
                bm25_bonus = min(3.0, abs(float(ebm25)) * 0.25) if ebm25 and ebm25 < 0 else 0.0
                total_score = kw_score + bm25_bonus
                if total_score <= 0:
                    continue
                scored.append((total_score, ets, eid, edate, eroute, ekind, etitle, esummary, eblob))

            scored.sort(key=lambda x: (-x[0], -x[1]))
            max_len = None if full_text else 220
            return [
                {
                    "id": eid,
                    "date": edate,
                    "route_key": eroute,
                    "kind": ekind,
                    "title": etitle,
                    "score": round(sc, 2),
                    "blob_sha256": eblob,
                    "snippet": esummary[:max_len],
                }
                for sc, _, eid, edate, eroute, ekind, etitle, esummary, eblob in scored[:limit]
            ]
        finally:
            conn.close()
    except Exception:
        return []


def get_recent_msg_span(route_key: str, count: int = 30) -> tuple[int, int]:
    """参数化安全查询某路由最近 count 条消息的 (start_id, end_id) 指针。"""
    rk = (route_key or "").strip()
    if not rk:
        return (0, 0)
    conn = _get_conn(readonly=True)
    try:
        row = conn.execute(
            "SELECT MIN(id), MAX(id) FROM (SELECT id FROM messages WHERE route_key = ? ORDER BY id DESC LIMIT ?)",
            (rk, max(1, int(count))),
        ).fetchone()
        if row and row[0] is not None and row[1] is not None:
            return (int(row[0]), int(row[1]))
        return (0, 0)
    finally:
        conn.close()


def list_or_search_l1_index(
    query_text: str = "",
    route_key: str = "",
    kind: str = "",
    limit: int = 15,
) -> list[dict]:
    """L1 高线索目录原语：无 query 时按时间倒序列出目录指针；有 query 时 FTS5 trigram + LIKE 补召回。"""
    init_c = _get_conn(readonly=False)
    init_c.close()
    conn = _get_conn(readonly=True)
    rk = (route_key or "").strip()
    kd = (kind or "").strip()
    q = (query_text or "").strip()
    try:
        if not q:
            where_parts = ["1=1"]
            params: list = []
            if rk:
                where_parts.append("route_key = ?")
                params.append(rk)
            if kd:
                where_parts.append("kind = ?")
                params.append(kd)
            rows = conn.execute(
                "SELECT id, date_str, route_key, kind, title, summary, start_msg_id, end_msg_id, msg_count, tags "
                f"FROM l1_index WHERE {' AND '.join(where_parts)} ORDER BY ts DESC, id DESC LIMIT ?",
                params + [int(limit)],
            ).fetchall()
        else:
            kws = _parse_query_terms(q)
            if not kws:
                return []
            trigram_kws = [k for k in kws if len(k) >= 3]
            found_map: dict[int, tuple] = {}
            if trigram_kws:
                fts_expr = " OR ".join(_fts_quote(k) for k in trigram_kws if _fts_quote(k))
                if fts_expr:
                    where_parts = ["l1_index_fts MATCH ?"]
                    params = [fts_expr]
                    if rk:
                        where_parts.append("i.route_key = ?")
                        params.append(rk)
                    if kd:
                        where_parts.append("i.kind = ?")
                        params.append(kd)
                    try:
                        fts_rows = conn.execute(
                            "SELECT i.id, i.date_str, i.route_key, i.kind, i.title, i.summary, i.start_msg_id, i.end_msg_id, i.msg_count, i.tags "
                            "FROM l1_index_fts JOIN l1_index i ON i.id = l1_index_fts.rowid "
                            f"WHERE {' AND '.join(where_parts)} ORDER BY bm25(l1_index_fts) ASC, i.ts DESC LIMIT ?",
                            params + [int(limit)],
                        ).fetchall()
                        for r in fts_rows:
                            found_map[r[0]] = r
                    except sqlite3.OperationalError:
                        pass
            if len(found_map) < int(limit):
                like_clauses = " OR ".join(["(title LIKE ? OR summary LIKE ? OR tags LIKE ?)"] * len(kws))
                where_parts = [f"({like_clauses})"]
                params = []
                for k in kws:
                    params.extend([f"%{k}%", f"%{k}%", f"%{k}%"])
                if rk:
                    where_parts.append("route_key = ?")
                    params.append(rk)
                if kd:
                    where_parts.append("kind = ?")
                    params.append(kd)
                like_rows = conn.execute(
                    "SELECT id, date_str, route_key, kind, title, summary, start_msg_id, end_msg_id, msg_count, tags "
                    f"FROM l1_index WHERE {' AND '.join(where_parts)} ORDER BY ts DESC, id DESC LIMIT ?",
                    params + [int(limit)],
                ).fetchall()
                for r in like_rows:
                    if r[0] not in found_map:
                        found_map[r[0]] = r
            rows = list(found_map.values())[: int(limit)]

        return [
            {
                "id": r[0],
                "date": r[1],
                "route_key": r[2],
                "kind": r[3],
                "title": r[4],
                "summary": r[5],
                "start_msg_id": r[6],
                "end_msg_id": r[7],
                "msg_count": r[8],
                "tags": r[9],
            }
            for r in rows
        ]
    finally:
        conn.close()


def range_context(route_key: str, start_id: int, end_id: int, limit: int = 60) -> dict:
    """L1 -> L2 一跳钻取原语：按目录里的 (route_key, start_msg_id, end_msg_id) 拉出完整无损对话段。"""
    rk = (route_key or "").strip()
    lo, hi = min(int(start_id), int(end_id)), max(int(start_id), int(end_id))
    conn = _get_conn(readonly=True)
    try:
        rows = conn.execute(
            "SELECT id, ts, date_str, route_key, sender_id, sender_name, role, content, msg_id "
            "FROM messages WHERE route_key = ? AND id BETWEEN ? AND ? ORDER BY id ASC LIMIT ?",
            (rk, lo, hi, int(limit) + 1),
        ).fetchall()
        truncated = len(rows) > int(limit)
        rows = rows[: int(limit)]
        return {
            "route_key": rk,
            "start_id": lo,
            "end_id": hi,
            "count": len(rows),
            "truncated": truncated,
            "messages": [
                {
                    "id": r[0],
                    "date": r[2],
                    "sender_id": r[4],
                    "sender_name": "星辉" if r[6] == "assistant" else (r[5] or r[4]),
                    "role": r[6],
                    "content": r[7],
                }
                for r in rows
            ],
        }
    finally:
        conn.close()


def describe_archive() -> dict:
    """Tardigrade 原语 1 (describe)：返回 L1+L2 原话/事件/目录库结构、blobs 与 FTS5 状态。"""
    init_c = _get_conn(readonly=False)
    init_c.close()
    conn = _get_conn(readonly=True)
    try:
        total = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        total_events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        total_l1 = conn.execute("SELECT COUNT(*) FROM l1_index").fetchone()[0]
        span = conn.execute("SELECT MIN(date_str), MAX(date_str) FROM messages").fetchone()
        fts_ok = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'"
            ).fetchone()
        )
        routes = conn.execute(
            """
            SELECT route_key, COUNT(*) AS cnt, MIN(date_str) AS first_at, MAX(date_str) AS last_at
            FROM messages
            GROUP BY route_key
            ORDER BY cnt DESC
            """
        ).fetchall()
        event_kinds = conn.execute(
            "SELECT kind, COUNT(*) AS cnt FROM events GROUP BY kind ORDER BY cnt DESC"
        ).fetchall()
        cols = [r[1] + ":" + r[2] for r in conn.execute("PRAGMA table_info(messages)").fetchall()]
        size_kb = round(os.path.getsize(ARCHIVE_DB_PATH) / 1024.0, 1) if os.path.exists(ARCHIVE_DB_PATH) else 0.0

        blob_count = 0
        blob_bytes = 0
        if os.path.isdir(BLOBS_DIR):
            for root, _, files in os.walk(BLOBS_DIR):
                for fn in files:
                    if fn.endswith(".txt"):
                        blob_count += 1
                        try:
                            blob_bytes += os.path.getsize(os.path.join(root, fn))
                        except OSError:
                            pass

        return {
            "db_path": ARCHIVE_DB_PATH,
            "size_kb": size_kb,
            "sqlite_version": sqlite3.sqlite_version,
            "fts5_trigram_enabled": fts_ok,
            "total_messages": int(total),
            "total_events": int(total_events),
            "total_l1_index": int(total_l1),
            "blobs_count": blob_count,
            "blobs_kb": round(blob_bytes / 1024.0, 1),
            "earliest": span[0] if span else None,
            "latest": span[1] if span else None,
            "schema": cols,
            "event_kinds": [{"kind": k, "count": c} for k, c in event_kinds],
            "routes": [
                {"route_key": rk, "count": cnt, "first_at": f, "last_at": l}
                for rk, cnt, f, l in routes
            ],
        }
    finally:
        conn.close()


def window_context(row_id: int, before: int = 5, after: int = 5) -> dict:
    """Tardigrade 原语扩展 (window)：按消息 id 一跳展开同路由前后完整无损原始对话。"""
    conn = _get_conn(readonly=True)
    try:
        anchor = conn.execute(
            "SELECT id, ts, date_str, route_key, sender_id, sender_name, role, content, msg_id FROM messages WHERE id = ?",
            (int(row_id),),
        ).fetchone()
        if not anchor:
            return {"found": False, "row_id": row_id, "messages": []}
        rk = anchor[3]
        prev_rows = conn.execute(
            "SELECT id, ts, date_str, route_key, sender_id, sender_name, role, content, msg_id "
            "FROM messages WHERE route_key = ? AND id < ? ORDER BY id DESC LIMIT ?",
            (rk, int(row_id), max(0, int(before))),
        ).fetchall()
        next_rows = conn.execute(
            "SELECT id, ts, date_str, route_key, sender_id, sender_name, role, content, msg_id "
            "FROM messages WHERE route_key = ? AND id > ? ORDER BY id ASC LIMIT ?",
            (rk, int(row_id), max(0, int(after))),
        ).fetchall()
        all_rows = list(reversed(prev_rows)) + [anchor] + list(next_rows)
        return {
            "found": True,
            "anchor_id": int(row_id),
            "route_key": rk,
            "messages": [
                {
                    "id": r[0],
                    "date": r[2],
                    "sender_id": r[4],
                    "sender_name": "星辉" if r[6] == "assistant" else (r[5] or r[4]),
                    "role": r[6],
                    "content": r[7],
                    "is_anchor": (r[0] == int(row_id)),
                }
                for r in all_rows
            ],
        }
    finally:
        conn.close()


def readonly_query(sql: str, limit: int = 50) -> dict:
    """
    Tardigrade 原语 3 (query)：物理只读模式执行只读 SQL。
    仅允许单条 SELECT / WITH / EXPLAIN 语句，底层连接启用 ?mode=ro + PRAGMA query_only=ON。
    """
    raw = (sql or "").strip()
    if not raw:
        raise ValueError("SQL 语句不能为空")
    # 去掉末尾单个分号，禁止多语句拼接
    cleaned = raw[:-1].strip() if raw.endswith(";") else raw
    if ";" in cleaned:
        raise ValueError("仅允许执行单条只读 SQL 语句（禁止包含分号多语句）")
    first_kw = cleaned.split(None, 1)[0].upper()
    if first_kw not in ("SELECT", "WITH", "EXPLAIN"):
        raise ValueError(f"安全拦截：只读查询仅允许 SELECT / WITH / EXPLAIN，收到 {first_kw}")

    conn = _get_conn(readonly=True)
    try:
        cur = conn.execute(cleaned)
        cols = [d[0] for d in (cur.description or [])]
        fetched = cur.fetchmany(int(limit) + 1)
        truncated = len(fetched) > int(limit)
        rows = fetched[: int(limit)]
        return {
            "columns": cols,
            "rows": [list(r) for r in rows],
            "row_count": len(rows),
            "truncated": truncated,
        }
    finally:
        conn.close()


def recall_for_prompt(
    route_key: str,
    query_text: str,
    limit: int = 2,
    exclude_recent_sec: float = 900.0,
) -> str:
    """
    克制版自动冷回忆：
    1. 仅当消息包含明确回溯线索词时触发；
    2. 严格按 route_key 物理隔离（绝不串私聊进群）；
    3. 仅返回 15 分钟以前的高置信度匹配原话（最多 2 段），否则返回空字符串。
    """
    if not query_text or not RECALL_TRIGGER_RE.search(query_text):
        return ""
    hits = search_archive(
        route_key=route_key,
        query_text=query_text,
        limit=limit,
        exclude_recent_sec=exclude_recent_sec,
        context_neighbors=1,
    )
    if not hits:
        return ""
    # 提高阈值：仅显式回溯旧事时补充最多 1 条精确原话摘录（常规跨天语义联想已由 shared_memory 3.0 统一路由，避免重复注入耗 Token）
    good = [h for h in hits if h["score"] >= 1.8]
    if not good:
        return ""
    h = good[0]
    return f"【原话回溯】[{h['date']}] {str(h['snippet'])[:150]}"


def get_anti_repeat_hint(route_key: str, recent_limit: int = 8) -> str:
    """
    反复读与表达多样性守卫：
    分析星辉在该路由下最近 N 次发言的起手词与高频口癖。
    仅在检测到明显复读倾向时输出极简提醒，平时返回空字符串。
    """
    rk = (route_key or "").strip()
    if not rk:
        return ""
    try:
        conn = _get_conn()
        try:
            rows = conn.execute(
                "SELECT content FROM messages WHERE route_key = ? AND role = 'assistant' ORDER BY ts DESC LIMIT ?",
                (rk, recent_limit),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return ""

    if len(rows) < 3:
        return ""

    texts = [str(r[0] or "").strip() for r in rows if r and r[0]]
    openers: list[str] = []
    habit_counter: Counter[str] = Counter()

    _COMMON_HABITS = (
        "收到", "好嘞", "哈哈", "确实", "说实话", "懂你", "没问题", "稳了",
        "太香了", "真香", "焊死", "安排上", "妥妥", "绝了", "绷不住",
    )

    for t in texts:
        first_seg = t.split(" / ")[0].strip()
        # 提取前 2~3 个汉字作为起手特征
        m = re.match(r"^[\u4e00-\u9fff]{2,3}", first_seg)
        if m:
            openers.append(m.group(0))
        for h in _COMMON_HABITS:
            if h in t:
                habit_counter[h] += 1

    repeated_openers = [w for w, c in Counter(openers).items() if c >= 2][:2]
    repeated_habits = [w for w, c in habit_counter.items() if c >= 3 and w not in repeated_openers][:2]

    if not repeated_openers and not repeated_habits:
        return ""

    parts = []
    if repeated_openers:
        parts.append("起手词「" + " / ".join(repeated_openers) + "」")
    if repeated_habits:
        parts.append("口癖「" + " / ".join(repeated_habits) + "」")

    return (
        f"【反复读多样性提醒】你最近几轮已经反复用过{'和'.join(parts)}，"
        f"这轮换个新鲜自然的起手和节奏，别掉进复读机惯性。"
    )


def main():
    parser = argparse.ArgumentParser(description="星辉 L1+L2 无损原话与事件档案馆 (SQLite WAL + FTS5 + Blobs)")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("describe", help="查看 L1+L2 三表结构、blobs、路由分布与 FTS5 状态")
    sub.add_parser("stats", help="describe 的兼容别名")
    sub.add_parser("rebuild-fts", help="手动重建三张表的 FTS5 trigram 全文索引")

    si = sub.add_parser("index", help="查看或检索 L1 高线索目录指针（一跳定位 L2 消息区间）")
    si.add_argument("query", nargs="?", default="", help="可选搜索词")
    si.add_argument("--route", default="", help="可选按路由过滤")
    si.add_argument("--kind", default="", help="可选过滤 compact / daily / topic")
    si.add_argument("--limit", type=int, default=15)
    si.add_argument("--sync-daily", action="store_true", help="先 0-Token 自动扫描补齐每日 L1 目录")

    sp = sub.add_parser("search", help="FTS5 + BM25 联合检索历史原话、工具事件与 L1 目录")
    sp.add_argument("query", help="检索关键词或句子")
    sp.add_argument("--scope", choices=["all", "messages", "events", "index"], default="all", help="检索范围，默认 all")
    sp.add_argument("--route", default="", help="可选路由隔离，如 private_100000001 / group_200000002")
    sp.add_argument("--sender", default="", help="可选按发言人昵称或 QQ 号过滤（messages 生效）")
    sp.add_argument("--kind", default="", help="可选按事件/目录类型过滤（events/index 生效）")
    sp.add_argument("--since", default="", help="可选起始时间，如 2026-12-20 或 '2026-12-20 18:00'")
    sp.add_argument("--until", default="", help="可选截止时间，如 2026-12-21")
    sp.add_argument("--neighbors", type=int, default=1, help="前后各还原几条上下文")
    sp.add_argument("--limit", type=int, default=8)
    sp.add_argument("--full", action="store_true", help="不截断内容")

    sw = sub.add_parser("window", help="按消息 ID 一跳展开前后完整原始对话")
    sw.add_argument("row_id", type=int, help="消息 ID（如 search 返回的 #id）")
    sw.add_argument("--before", type=int, default=5)
    sw.add_argument("--after", type=int, default=5)

    sr = sub.add_parser("range", help="按 L1 目录指针 (route_key, start_id, end_id) 一跳展开整段无损对话")
    sr.add_argument("route_key", help="路由键，如 private_100000001")
    sr.add_argument("start_id", type=int)
    sr.add_argument("end_id", type=int)
    sr.add_argument("--limit", type=int, default=60)

    sb = sub.add_parser("blob", help="按 SHA-256 前缀无损读取外置大正文")
    sb.add_argument("sha", help="blob 的完整或前 6+ 位 SHA-256")
    sb.add_argument("--offset", type=int, default=0)
    sb.add_argument("--limit", type=int, default=8000)

    sl = sub.add_parser("log-event", help="手动记录一条无损工具/排障/命令事件到 L2 events 表")
    sl.add_argument("kind", help="事件类型，如 cmd / web_read / media_send / debug / note")
    sl.add_argument("title", help="简短标题")
    sl.add_argument("content", help="完整正文（超过2000字自动外置到 blobs）")
    sl.add_argument("--route", default="", help="可选关联路由")
    sl.add_argument("--meta", default="", help="可选 JSON 元数据")

    sq = sub.add_parser("query", help="物理只读模式执行只读 SQL 查询")
    sq.add_argument("sql", help="只读 SELECT / WITH / EXPLAIN 语句")
    sq.add_argument("--limit", type=int, default=50)
    sq.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 格式输出")

    args = parser.parse_args()
    if args.cmd in ("describe", "stats"):
        info = describe_archive()
        print(f"[L1+L2 无损档案馆] {info['db_path']} ({info['size_kb']} KB)")
        print(
            f"SQLite {info['sqlite_version']} | FTS5(trigram): {'ON' if info['fts5_trigram_enabled'] else 'OFF'} | "
            f"原话(messages): {info['total_messages']} | 事件(events): {info['total_events']} | "
            f"L1目录(l1_index): {info['total_l1_index']} | 外置Blobs: {info['blobs_count']} 个 ({info['blobs_kb']} KB)"
        )
        print(f"原话时间跨度: {info['earliest']} ~ {info['latest']}")
        print(f"表字段 (messages): {', '.join(info['schema'])}")
        if info["event_kinds"]:
            ek_str = ", ".join(f"{e['kind']}:{e['count']}" for e in info["event_kinds"])
            print(f"事件分布 (events): {ek_str}")
        print("路由分布:")
        for r in info["routes"][:15]:
            print(f"  - {r['route_key']}: {r['count']} 条 ({r['first_at']} ~ {r['last_at']})")
    elif args.cmd == "rebuild-fts":
        t0 = time.perf_counter()
        counts = rebuild_fts()
        ms = (time.perf_counter() - t0) * 1000
        print(
            f"[FTS5 索引重建完成] messages={counts['messages']} | events={counts['events']} | "
            f"l1_index={counts['l1_index']}，耗时 {ms:.1f} ms"
        )
    elif args.cmd == "index":
        t0 = time.perf_counter()
        if args.sync_daily:
            synced = sync_daily_l1_index()
            print(f"[L1 每日目录同步] 更新/新增 {synced} 条 0-Token 目录指针")
        rows = list_or_search_l1_index(
            query_text=args.query, route_key=args.route, kind=args.kind, limit=args.limit
        )
        ms = (time.perf_counter() - t0) * 1000
        if not rows:
            print(f"[L1 目录] 暂无匹配记录 ({ms:.1f} ms)，可运行 `chat_archive.py index --sync-daily` 生成历史目录")
            return
        print(f"[L1 高线索目录] 共 {len(rows)} 条 ({ms:.1f} ms):")
        for r in rows:
            ptr = f"#{r['start_msg_id']}..#{r['end_msg_id']}" if r["start_msg_id"] else "-"
            print(f"- [L1#{r['id']} {r['date']} | {r['kind']} | {r['route_key']} | {ptr}] {r['title']}")
            print(f"    {r['summary'][:220]}")
    elif args.cmd == "search":
        t0 = time.perf_counter()
        scope = args.scope
        found_any = False
        if scope in ("all", "messages"):
            hits = fts_search(
                query_text=args.query,
                route_key=args.route,
                sender=args.sender,
                since=args.since,
                until=args.until,
                limit=args.limit,
                context_neighbors=args.neighbors,
                full_text=args.full,
            )
            if hits:
                found_any = True
                print(f"[L2 原话命中 {len(hits)} 条]:")
                for h in hits:
                    print(f"- #{h['id']} [{h['date']}] ({h['route_key']} | score={h['score']}) {h['snippet']}")
        if scope in ("all", "events"):
            ev_hits = search_events(
                query_text=args.query,
                route_key=args.route,
                kind=args.kind,
                since=args.since,
                until=args.until,
                limit=args.limit,
                full_text=args.full,
            )
            if ev_hits:
                found_any = True
                print(f"[L2 事件命中 {len(ev_hits)} 条]:")
                for e in ev_hits:
                    btag = f" | blob:{e['blob_sha256'][:10]}" if e["blob_sha256"] else ""
                    print(f"- E#{e['id']} [{e['date']}] ({e['kind']}{btag} | score={e['score']}) {e['title']} :: {e['snippet']}")
        if scope in ("all", "index"):
            idx_hits = list_or_search_l1_index(
                query_text=args.query,
                route_key=args.route,
                kind=args.kind,
                limit=min(args.limit, 6),
            )
            if idx_hits:
                found_any = True
                print(f"[L1 目录命中 {len(idx_hits)} 条]:")
                for r in idx_hits:
                    ptr = f"#{r['start_msg_id']}..#{r['end_msg_id']}" if r["start_msg_id"] else "-"
                    print(f"- L1#{r['id']} [{r['date']}] ({r['route_key']} {ptr}) {r['title']} :: {r['summary'][:140]}")
        ms = (time.perf_counter() - t0) * 1000
        if not found_any:
            print(f"[档案馆] scope={scope} 未找到与「{args.query}」相关的记录 ({ms:.1f} ms)")
        else:
            print(f"(总耗时 {ms:.1f} ms)")
    elif args.cmd == "window":
        res = window_context(args.row_id, before=args.before, after=args.after)
        if not res["found"]:
            print(f"[L2 档案馆] 未找到消息 #{args.row_id}")
            return
        print(f"[L2 完整上下文] 路由={res['route_key']} 锚点=#{res['anchor_id']}:")
        for m in res["messages"]:
            mark = "▶ " if m["is_anchor"] else "  "
            print(f"{mark}#{m['id']} [{m['date']}] {m['sender_name']}: {m['content']}")
    elif args.cmd == "range":
        res = range_context(args.route_key, args.start_id, args.end_id, limit=args.limit)
        print(f"[L2 区间原话] 路由={res['route_key']} #{res['start_id']}..#{res['end_id']} (共 {res['count']} 条):")
        for m in res["messages"]:
            print(f"  #{m['id']} [{m['date']}] {m['sender_name']}: {m['content']}")
        if res["truncated"]:
            print(f"... (已截断，仅显示前 {args.limit} 条，可调大 --limit)")
    elif args.cmd == "blob":
        res = read_blob(args.sha, offset=args.offset, limit=args.limit)
        if not res.get("found"):
            print(f"[Blob 读取失败] {res.get('error')}", file=sys.stderr)
            sys.exit(1)
        print(f"[L2 外置 Blob] sha256={res['sha256']} | 字符={res['offset']}..{res['offset']+res['returned_chars']}/{res['total_chars']}")
        print("-" * 60)
        print(res["content"])
        if res["truncated"]:
            print(f"\n... (剩余 {res['total_chars'] - res['offset'] - res['returned_chars']} 字符，可用 --offset {res['offset'] + res['returned_chars']} 继续读取)")
    elif args.cmd == "log-event":
        meta_obj = None
        if args.meta:
            try:
                meta_obj = json.loads(args.meta)
            except Exception:
                meta_obj = {"raw_meta": args.meta}
        eid = archive_event(args.kind, args.title, args.content, route_key=args.route, meta=meta_obj)
        print(f"[L2 事件已入库] E#{eid} ({args.kind}) {args.title}")
    elif args.cmd == "query":
        try:
            res = readonly_query(args.sql, limit=args.limit)
        except Exception as e:
            print(f"[只读 SQL 错误] {e}", file=sys.stderr)
            sys.exit(1)
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(" | ".join(res["columns"]))
            print("-" * 60)
            for row in res["rows"]:
                print(" | ".join(str(x) for x in row))
            if res["truncated"]:
                print(f"... (已截断，仅显示前 {args.limit} 行)")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
