#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把 OpenViking 的真实记忆文件（markdown）导入 self-memory SQLite。

只读源目录，绝不修改原始数据。
用法：
    python ingest.py [--src DIR] [--db FILE] [--reset]
"""
from portable_paths import MEMORY_HOME
from memory_store import migrate,snapshot
import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

DEFAULT_SRC = str(MEMORY_HOME / "source/viking")
DEFAULT_DB = str(MEMORY_HOME / "selfmem.db")

CHUNK_TARGET = 1200      # 目标块大小（字符）
CHUNK_OVERLAP = 1        # 相邻块重叠段落数

FIELDS_RE = re.compile(r"<!--\s*MEMORY_FIELDS\s*(\{.*?\})\s*-->", re.S)
SUMMARY_RE = re.compile(r"^#\s*Summary\s*\n(.+?)(?=\n#\s|\n<!--|\Z)", re.S | re.M)
TITLE_RE = re.compile(r"^#\s+(.+)$", re.M)
DATE_DIR_RE = re.compile(r"(\d{4})[/\\](\d{2})[/\\](\d{2})")
PRIVACY_RE = re.compile(r"\{\{ov_privacy:")


def rel_id(rel: Path) -> str:
    """相对路径 -> viking:// URI（与旧系统一致，便于对照）"""
    parts = [p for p in rel.parts]
    # default\user\default\memories\... -> viking://user/default/memories/...
    if parts and parts[0] == "default":
        parts = parts[1:]
    return "viking://" + "/".join(parts)


def classify(rel: Path):
    """返回 (kind, subtype)"""
    s = rel.as_posix()
    if "/memories/events/" in "/" + s:
        return "events", None
    if "/memories/preferences/" in "/" + s:
        return "preferences", None
    if "/memories/entities/" in "/" + s:
        return "entities", None
    if s.startswith("default/user/default/memories/"):
        return "system", rel.stem
    if s.startswith("default/agent/"):
        return "agent", None
    if s.startswith("default/system/"):
        return "system", None
    if s.startswith("default/resources/"):
        return "resources", None
    return "other", None


def parse_fields(text: str):
    m = FIELDS_RE.search(text)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def parse_body(text: str) -> str:
    """去掉 MEMORY_FIELDS 注释块，保留人读正文"""
    return FIELDS_RE.sub("", text).strip()


def parse_summary(text: str, body: str, fields) -> str:
    if fields and isinstance(fields, dict):
        for k in ("summary", "abstract"):
            if fields.get(k):
                return str(fields[k])[:600]
    m = SUMMARY_RE.search(text)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()[:600]
    # 退化：正文首段（跳过标题行）
    for line in body.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and not line.startswith("<!--"):
            return line[:600]
    return ""


def parse_title(rel: Path, text: str, fields) -> str:
    if fields and isinstance(fields, dict):
        for k in ("event_name", "name", "topic", "category"):
            if fields.get(k):
                return str(fields[k])[:200]
    m = TITLE_RE.search(text)
    if m:
        return m.group(1).strip()[:200]
    return rel.stem


def parse_created(rel: Path, mtime: float) -> str:
    m = DATE_DIR_RE.search(rel.as_posix())
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return time.strftime("%Y-%m-%d", time.localtime(mtime))


def chunk_text(body: str):
    """按段落聚合成 ~CHUNK_TARGET 字符的块，块间重叠 CHUNK_OVERLAP 段"""
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if not paras:
        return [body] if body.strip() else []
    chunks, cur, cur_len = [], [], 0
    for p in paras:
        if cur_len + len(p) > CHUNK_TARGET and cur:
            chunks.append("\n\n".join(cur))
            cur = cur[-CHUNK_OVERLAP:] if CHUNK_OVERLAP else []
            cur_len = sum(len(x) for x in cur)
        cur.append(p)
        cur_len += len(p)
    if cur:
        chunks.append("\n\n".join(cur))
    return chunks



def store_document(con, *,doc_id,kind,subtype,title,summary,body,rel,created,mtime,fields,has_priv):
    """One bounded write transaction; check the current tombstone under its lock."""
    for attempt in range(3):
        try:
            con.execute('BEGIN IMMEDIATE')
            break
        except sqlite3.OperationalError as e:
            if 'locked' not in str(e).lower() or attempt==2:raise
            time.sleep(.05*(attempt+1))
    try:
        if con.execute('SELECT 1 FROM tombstones WHERE id=?',(doc_id,)).fetchone():
            con.rollback();return 'tombstoned',0
        previous=con.execute('SELECT revision,source_ref FROM docs WHERE id=?',(doc_id,)).fetchone()
        if previous and (previous[1] or '').startswith('manual:'):
            con.rollback();return 'protected',0
        if previous:snapshot(con,doc_id,'导入前版本')
        inserted_chunks=0
        con.execute(
            """INSERT INTO docs(id,kind,subtype,title,summary,body,source_path,created_at,mtime,n_chars,fields_json,has_privacy)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 kind=excluded.kind, subtype=excluded.subtype, title=excluded.title,
                 summary=excluded.summary, body=excluded.body, source_path=excluded.source_path,
                 created_at=excluded.created_at, mtime=excluded.mtime, n_chars=excluded.n_chars,
                 fields_json=excluded.fields_json, has_privacy=excluded.has_privacy""",
            (doc_id, kind, subtype, title, summary, body, rel.as_posix(),
             created, mtime, len(body),
             json.dumps(fields, ensure_ascii=False) if fields else None, has_priv),
        )
        # 重建该文档的分块（先删后插，保证幂等）
        con.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        for i, ck in enumerate(chunk_text(body)):
            con.execute(
                "INSERT INTO chunks(doc_id,seq,text,n_chars) VALUES(?,?,?,?)",
                (doc_id, i, ck, len(ck)),
            )
            inserted_chunks += 1
        if previous:
            con.execute('UPDATE docs SET revision=revision+1 WHERE id=?',(doc_id,))
        else:
            con.execute("UPDATE docs SET memory_layer=? WHERE id=?",('core' if kind=='preferences' else 'project',doc_id))
        snapshot(con,doc_id,'源文件导入')
        con.commit();return 'stored',inserted_chunks
    except Exception:
        con.rollback();raise


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=DEFAULT_SRC)
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--reset", action="store_true", help="重建数据库")
    args = ap.parse_args()

    src = Path(args.src)
    db_path = Path(args.db)
    if not src.exists():
        sys.exit(f"源目录不存在: {src}")
    db_path.parent.mkdir(parents=True, exist_ok=True)

    if args.reset and db_path.exists():
        db_path.unlink()

    con = sqlite3.connect(db_path,timeout=2)
    con.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))

    migrate(con)
    files = []
    for dirpath, dirnames, filenames in os.walk(src):
        for fn in filenames:
            if not fn.endswith(".md"):
                continue
            p = Path(dirpath) / fn
            rel = p.relative_to(src)
            # 派生的目录摘要不进主库（它们由真实记忆生成，会稀释检索）
            if fn in (".overview.md", ".abstract.md"):
                continue
            files.append((p, rel))
    files.sort(key=lambda x: x[1].as_posix())

    stats = {"docs": 0, "chunks": 0, "skipped": 0, "privacy": 0, "no_fields": 0, "unchanged": 0, "tombstoned": 0,"protected":0}
    by_kind = {}

    # 墓碑：被主动删除的记忆，不再重新导入（否则删了也会复活）
    tombstones = set()
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS tombstones "
            "(id TEXT PRIMARY KEY, deleted_at TEXT NOT NULL, reason TEXT)"
        )
        tombstones = {r[0] for r in con.execute("SELECT id FROM tombstones")}
    except Exception:
        pass

    # 已入库的文档指纹：未变化的文档不重建分块，避免向量被级联删除后重算
    existing = {}
    for r in con.execute("SELECT id, n_chars, mtime FROM docs"):
        existing[r[0]] = (r[1], r[2])

    for p, rel in files:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            print(f"  ! 读取失败 {rel}: {e}")
            stats["skipped"] += 1
            continue

        kind, subtype = classify(rel)
        fields = parse_fields(text)
        body = parse_body(text)
        doc_id = rel_id(rel)
        mtime = p.stat().st_mtime

        # 内容指纹未变 -> 跳过（不动 docs、不动 chunks、向量保持有效）
        prev = existing.get(doc_id)
        if prev and prev[0] == len(body) and abs((prev[1] or 0) - mtime) < 1e-6:
            stats["unchanged"] += 1
            by_kind[kind] = by_kind.get(kind, 0) + 1
            continue

        title = parse_title(rel, text, fields)
        summary = parse_summary(text, body, fields)
        created = parse_created(rel, mtime)
        has_priv = 1 if PRIVACY_RE.search(text) else 0
        if has_priv:
            stats["privacy"] += 1
        if not fields:
            stats["no_fields"] += 1
        result,chunk_count=store_document(con,doc_id=doc_id,kind=kind,subtype=subtype,title=title,summary=summary,body=body,
            rel=rel,created=created,mtime=mtime,fields=fields,has_priv=has_priv)
        if result!='stored':
            stats[result]+=1
            continue
        stats['chunks']+=chunk_count
        stats["docs"] += 1
        by_kind[kind] = by_kind.get(kind, 0) + 1

    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                ("ingested_at", time.strftime("%Y-%m-%d %H:%M:%S")))
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                ("source_root", str(src)))
    con.commit()
    con.execute("INSERT INTO fts(fts) VALUES('optimize')")
    con.commit()
    con.close()

    print("=" * 56)
    print(f"导入完成 -> {db_path}")
    print(f"  文档 {stats['docs']}   分块 {stats['chunks']}   跳过 {stats['skipped']}   未变 {stats['unchanged']}   墓碑 {stats['tombstoned']}")
    print(f"  含隐私占位符 {stats['privacy']}   无 MEMORY_FIELDS {stats['no_fields']}")
    print(f"  按类型: {by_kind}")
    print("=" * 56)


if __name__ == "__main__":
    main()