#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""为 self-memory 的分块生成向量（Ollama bge-m3，1024 维，本地、不联网花钱）。

用法：
    python embed.py [--db FILE] [--model bge-m3] [--batch 16] [--rebuild]
"""
from portable_paths import MEMORY_HOME
import argparse
import json
import sqlite3
import sys
import time
import os
import urllib.request

import numpy as np

DEFAULT_DB = str(MEMORY_HOME / "selfmem.db")
OLLAMA = os.environ.get("SELF_MEMORY_OLLAMA_URL", "http://127.0.0.1:11434/v1/embeddings")


def embed_batch(texts, model, timeout=120):
    payload = json.dumps({"model": model, "input": texts}).encode("utf-8")
    req = urllib.request.Request(
        OLLAMA, data=payload, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    out = [d["embedding"] for d in data["data"]]
    if len(out) != len(texts):
        raise RuntimeError(f"返回数量不符 {len(out)} != {len(texts)}")
    return out


def repair_missing(con, model, batch_size=16, embedder=embed_batch):
    """Generate outside the write transaction, then verify the exact chunk identity.

    An old rowid can be reused while Ollama is working. Never attach that old
    embedding to new content, and never replace a vector another writer supplied.
    """
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=10000")
    versions = con.execute("SELECT DISTINCT model, dim FROM vectors").fetchall()
    if any(m != model or d <= 0 for m, d in versions) or len(versions) > 1:
        raise ValueError(f"Existing embedding model/dimension mismatch: {versions}")
    expected_dim = versions[0][1] if versions else None
    rows = con.execute(
        "SELECT c.rowid,c.doc_id,c.text FROM chunks c LEFT JOIN vectors v ON v.chunk_rowid=c.rowid "
        "WHERE v.chunk_rowid IS NULL ORDER BY c.rowid"
    ).fetchall()
    report = {"pending": len(rows), "inserted": 0, "stale_or_complete": 0, "invalid": 0}
    for offset in range(0, len(rows), max(1, batch_size)):
        part = rows[offset:offset + max(1, batch_size)]
        vecs = embedder([r[2] for r in part], model)
        if len(vecs) != len(part):
            raise ValueError("Embedding response count does not match the batch")
        valid = []
        for row, vec in zip(part, vecs):
            arr = np.asarray(vec, dtype=np.float32)
            if arr.ndim != 1 or not arr.size or not np.isfinite(arr).all() or not np.linalg.norm(arr):
                report["invalid"] += 1
                continue
            if expected_dim is None:
                expected_dim = int(arr.size)
            if arr.size != expected_dim:
                report["invalid"] += 1
                continue
            valid.append((row, arr))
        con.execute("BEGIN IMMEDIATE")
        try:
            # Recheck model compatibility after asynchronous generation as well.
            current = con.execute("SELECT DISTINCT model,dim FROM vectors").fetchall()
            if any(m != model or d != expected_dim for m, d in current):
                raise ValueError("Embedding model changed while generating the batch")
            for (rowid, doc_id, text), arr in valid:
                cur = con.execute(
                    "INSERT INTO vectors(chunk_rowid,model,dim,vec) "
                    "SELECT c.rowid,?,?,? FROM chunks c WHERE c.rowid=? AND c.doc_id=? AND c.text=? "
                    "ON CONFLICT(chunk_rowid) DO NOTHING",
                    (model, expected_dim, arr.tobytes(), rowid, doc_id, text),
                )
                report["inserted" if cur.rowcount else "stale_or_complete"] += 1
            con.commit()
        except Exception:
            con.rollback()
            raise
        print(f"  已处理 {min(offset + len(part), len(rows))}/{len(rows)}，新增 {report['inserted']}", flush=True)
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--model", default="bge-m3")
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--rebuild", action="store_true")
    args = ap.parse_args()

    con = sqlite3.connect(args.db)
    if args.rebuild:
        con.execute("DELETE FROM vectors")
        con.commit()

    t0 = time.time()
    try:
        report = repair_missing(con, args.model, args.batch)
        if report["inserted"]:
            con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                        ("embedded_at", time.strftime("%Y-%m-%d %H:%M:%S")))
            con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", ("embed_model", args.model))
            con.commit()
    except Exception as e:
        con.close()
        print(f"向量补齐失败（已完成批次保留，可重试）：{e}")
        return 1

    dim = con.execute("SELECT dim FROM vectors LIMIT 1").fetchone()
    n = con.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
    con.close()
    print(f"\n完成：{n} 条向量，维度 {dim[0] if dim else '?'}，耗时 {time.time()-t0:.1f}s")
    print(json.dumps(report, ensure_ascii=False))
    return 1 if report["invalid"] else 0


if __name__ == "__main__":
    sys.exit(main())
