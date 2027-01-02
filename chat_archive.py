# -*- coding: utf-8 -*-
"""XingHui Layer-2 Conversation Archive (SQLite WAL + FTS5 Trigram).

Provides route-isolated, zero-dependency raw message persistence, full-text
search (FTS5 trigram + short-token LIKE fallback), context-window expansion,
and recall revocation compatibility.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import xh_config as xc


def archive_db_path() -> Path:
    return xc.DATA / "chat_archive.db"


def _ensure_fts(conn: sqlite3.Connection) -> None:
    existed = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'"
    ).fetchone()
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
    if not existed:
        conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
        conn.commit()


def _get_conn(readonly: bool = False) -> sqlite3.Connection:
    db_path = archive_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if readonly:
        if not db_path.exists():
            init_c = _get_conn(readonly=False)
            init_c.close()
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        conn.execute("PRAGMA query_only = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    conn = sqlite3.connect(str(db_path), timeout=5.0)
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
    conn.execute("CREATE INDEX IF NOT EXISTS idx_route_msgid ON messages(route_key, msg_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_date_str ON messages(date_str)")
    _ensure_fts(conn)
    return conn


def _clean_content(text: str) -> str:
    if not text:
        return ""
    s = str(text).replace("|||", " / ").strip()
    return re.sub(r"\s+", " ", s)


def archive_message(
    route_key: str,
    sender_name: str,
    content: str,
    role: str = "user",
    sender_id: str = "",
    msg_id: str = "",
    ts: float | None = None,
) -> bool:
    """Persist one route-isolated message with msg_id / 30s deduplication."""
    rk = (route_key or "").strip()
    clean = _clean_content(content)
    if not rk or not clean or clean in ("(空消息/纯媒体)", "[发送了图片/媒体]"):
        return False

    now_ts = float(ts) if ts is not None else time.time()
    date_str = datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d %H:%M")
    mid = str(msg_id or "").strip()

    try:
        conn = _get_conn(readonly=False)
        try:
            if mid:
                if conn.execute(
                    "SELECT 1 FROM messages WHERE route_key = ? AND msg_id = ? LIMIT 1",
                    (rk, mid),
                ).fetchone():
                    return False
            elif conn.execute(
                "SELECT 1 FROM messages WHERE route_key = ? AND role = ? AND content = ? AND ABS(ts - ?) < 30 LIMIT 1",
                (rk, role, clean, now_ts),
            ).fetchone():
                return False

            conn.execute(
                "INSERT INTO messages (ts, date_str, route_key, sender_id, sender_name, role, content, msg_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (now_ts, date_str, rk, str(sender_id or ""), str(sender_name or ""), role, clean, mid),
            )
            conn.commit()
            return True
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _fts_quote(term: str) -> str:
    cleaned = (term or "").replace('"', '""').strip()
    return f'"{cleaned}"' if cleaned else ""


def fts_search(
    query_text: str,
    route_key: str = "",
    limit: int = 8,
) -> list[dict]:
    """Search archived messages via FTS5 trigram + LIKE fallback for short terms."""
    rk = (route_key or "").strip()
    raw = (query_text or "").strip()
    if not raw:
        return []
    terms = [t for t in re.split(r"[\s,，;；]+", raw) if t][:6]
    if not terms:
        return []

    trigram_terms = [t for t in terms if len(t) >= 3]
    short_terms = [t for t in terms if len(t) < 3]

    try:
        conn = _get_conn(readonly=True)
        try:
            hits: dict[int, dict] = {}
            if trigram_terms:
                expr = " OR ".join(_fts_quote(t) for t in trigram_terms if _fts_quote(t))
                if expr:
                    where = ["messages_fts MATCH ?", "m.content != '[已撤回]'"]
                    params: list = [expr]
                    if rk:
                        where.append("m.route_key = ?")
                        params.append(rk)
                    sql = (
                        "SELECT m.id, m.date_str, m.route_key, m.sender_name, m.role, m.content, "
                        "bm25(messages_fts) AS rank "
                        "FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid "
                        f"WHERE {' AND '.join(where)} ORDER BY rank ASC, m.ts DESC LIMIT ?"
                    )
                    params.append(max(1, int(limit)) * 3)
                    try:
                        for row in conn.execute(sql, params).fetchall():
                            hits[row[0]] = {
                                "id": row[0],
                                "date": row[1],
                                "route_key": row[2],
                                "sender": row[3],
                                "role": row[4],
                                "content": row[5],
                                "rank": float(row[6]),
                            }
                    except sqlite3.OperationalError:
                        pass

            if short_terms or len(hits) < limit:
                like_terms = short_terms or terms
                like_sql = " OR ".join(["content LIKE ?"] * len(like_terms))
                where = [f"({like_sql})", "content != '[已撤回]'"]
                params = [f"%{t}%" for t in like_terms]
                if rk:
                    where.append("route_key = ?")
                    params.append(rk)
                sql = (
                    "SELECT id, date_str, route_key, sender_name, role, content "
                    f"FROM messages WHERE {' AND '.join(where)} ORDER BY ts DESC LIMIT ?"
                )
                params.append(max(1, int(limit)) * 3)
                for row in conn.execute(sql, params).fetchall():
                    if row[0] not in hits:
                        hits[row[0]] = {
                            "id": row[0],
                            "date": row[1],
                            "route_key": row[2],
                            "sender": row[3],
                            "role": row[4],
                            "content": row[5],
                            "rank": 0.0,
                        }

            ordered = sorted(hits.values(), key=lambda x: (x["rank"], -x["id"]))
            return ordered[: max(1, int(limit))]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def read_window(row_id: int, route_key: str = "", radius: int = 5) -> list[dict]:
    """Read surrounding archived messages around `row_id` within the same route."""
    try:
        conn = _get_conn(readonly=True)
        try:
            anchor = conn.execute(
                "SELECT id, route_key FROM messages WHERE id = ?",
                (int(row_id),),
            ).fetchone()
            if not anchor:
                return []
            rk = route_key or anchor[1]
            if anchor[1] != rk:
                return []
            rows = conn.execute(
                "SELECT id, date_str, sender_name, role, content FROM messages "
                "WHERE route_key = ? AND id BETWEEN ? AND ? ORDER BY id ASC",
                (rk, int(row_id) - max(1, radius), int(row_id) + max(1, radius)),
            ).fetchall()
            return [
                {"id": r[0], "date": r[1], "sender": r[2], "role": r[3], "content": r[4]}
                for r in rows
            ]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def describe() -> dict:
    """Return archive summary statistics (message counts and routes)."""
    db_path = archive_db_path()
    if not db_path.exists():
        return {"exists": False, "path": str(db_path), "total_messages": 0, "routes": {}}
    conn = _get_conn(readonly=True)
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
        routes = {
            r[0]: int(r[1])
            for r in conn.execute(
                "SELECT route_key, COUNT(*) FROM messages GROUP BY route_key ORDER BY COUNT(*) DESC"
            ).fetchall()
        }
        return {"exists": True, "path": str(db_path), "total_messages": total, "routes": routes}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="XingHui Layer-2 Conversation Archive CLI")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("describe", help="Show archive statistics")
    p_search = sub.add_parser("search", help="Full-text search archived messages")
    p_search.add_argument("query")
    p_search.add_argument("--route", default="")
    p_search.add_argument("-k", "--limit", type=int, default=8)
    p_win = sub.add_parser("window", help="Expand context window around message row ID")
    p_win.add_argument("row_id", type=int)
    p_win.add_argument("--route", default="")
    p_win.add_argument("--radius", type=int, default=5)
    args = parser.parse_args(argv)
    if args.cmd == "describe":
        print(json.dumps(describe(), ensure_ascii=False, indent=2))
    elif args.cmd == "search":
        print(json.dumps(fts_search(args.query, route_key=args.route, limit=args.limit), ensure_ascii=False, indent=2))
    elif args.cmd == "window":
        print(json.dumps(read_window(args.row_id, route_key=args.route, radius=args.radius), ensure_ascii=False, indent=2))
    else:
        parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
