#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""self-memory 混合检索：向量语义 + FTS 关键词。

用法：
    python search.py "查询内容" [-k 8] [--kind events] [--json] [--explain]
"""
from portable_paths import MEMORY_HOME
import argparse
import json
import sqlite3
import sys
import time
import urllib.request
import os
from pathlib import Path
from memory_store import scope_key,utcnow
import decay

import numpy as np

DEFAULT_DB = str(MEMORY_HOME / "selfmem.db")
OLLAMA = os.environ.get('SELF_MEMORY_OLLAMA_URL',"http://127.0.0.1:11434/v1/embeddings")

W_VEC = 0.72
W_FTS = 0.28


def embed_one(text, model="bge-m3"):
    payload = json.dumps({"model": model, "input": [text]}).encode("utf-8")
    req = urllib.request.Request(OLLAMA, data=payload,
                                headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode("utf-8"))
    return np.asarray(data["data"][0]["embedding"], dtype=np.float32)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("-k", type=int, default=8)
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--kind", default=None, help="events / preferences / entities")
    ap.add_argument('--scope',default='global',help='global、项目名称/路径，或 * 显式搜索全部项目')
    ap.add_argument('--layer',choices=['core','project','temporary'])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--explain", action="store_true", help="显示向量/关键词分项")
    args = ap.parse_args()
    if args.json and hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')

    con = sqlite3.connect(Path(args.db).resolve().as_uri()+'?mode=ro',uri=True)
    con.row_factory = sqlite3.Row
    where=["d.status='active'","(d.expires_at IS NULL OR d.expires_at>?)"]
    filters=[utcnow()]
    if args.scope!='*':
        where.append("(d.scope=? OR d.scope='global')");filters.append(scope_key(args.scope))
    if args.kind:where.append('d.kind=?');filters.append(args.kind)
    if args.layer:where.append('d.memory_layer=?');filters.append(args.layer)
    condition=' AND '.join(where)
    allowed={r[0] for r in con.execute('SELECT c.rowid FROM chunks c JOIN docs d ON d.id=c.doc_id WHERE '+condition,filters)}

    # ---------- 1) 向量召回 ----------
    q = embed_one(args.query)
    rows = con.execute("SELECT v.chunk_rowid,v.dim,v.vec FROM vectors v JOIN chunks c ON c.rowid=v.chunk_rowid JOIN docs d ON d.id=c.doc_id WHERE "+condition,filters).fetchall()
    if not rows:
        if args.json:print('[]');return
        sys.exit("没有向量，请先运行 embed.py")
    dim = rows[0]["dim"]
    ids = np.empty(len(rows), dtype=np.int64)
    mat = np.empty((len(rows), dim), dtype=np.float32)
    for i, r in enumerate(rows):
        ids[i] = r["chunk_rowid"]
        mat[i] = np.frombuffer(r["vec"], dtype=np.float32)
    # 归一化后点积 = 余弦
    mat /= (np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9)
    qn = q / (np.linalg.norm(q) + 1e-9)
    sims = mat @ qn

    vec_score = {}
    for rid, s in zip(ids.tolist(), sims.tolist()):
        vec_score[rid] = float(s)

    # ---------- 2) 关键词召回（trigram 逐词匹配，不要求整句连续出现） ----------
    def terms(q):
        """把查询切成可匹配的词：空格/标点分隔；中文长串补 3-gram 兜底"""
        raw = [t for t in __import__("re").split(r"[\s,，。;；:：!！?？、/\\|()（）\[\]【】\"']+", q) if t]
        out = []
        for t in raw:
            if len(t) >= 3:
                out.append(t)
            # 纯中文长词再切出前 4 字，提高召回
            if len(t) > 6 and __import__("re").search(r"[\u4e00-\u9fff]", t):
                out.append(t[:4])
        return list(dict.fromkeys(out))

    # 按 bm25 量级累加 + 词覆盖度（与 search-core.mjs 完全一致，保证 A/B 可比）
    fts_sum, fts_cnt = {}, {}
    tl = terms(args.query)
    for t in tl:
        try:
            for r in con.execute(
                "SELECT rowid, bm25(fts) AS s FROM fts WHERE fts MATCH ? ORDER BY s LIMIT 120",
                (f'"{t}"',),
            ).fetchall():
                rid = int(r["rowid"])
                if rid not in allowed:continue
                mag = max(0.0, -float(r["s"]))     # bm25 越负越相关
                fts_sum[rid] = fts_sum.get(rid, 0.0) + mag
                fts_cnt[rid] = fts_cnt.get(rid, 0) + 1
        except sqlite3.OperationalError:
            continue

    n_terms = max(1, len(tl))
    f_raw_max = max(fts_sum.values()) if fts_sum else 0.0
    fts_score = {}
    if f_raw_max > 0:
        for rid, s in fts_sum.items():
            coverage = fts_cnt.get(rid, 1) / n_terms
            fts_score[rid] = (s / f_raw_max) * coverage

    # ---------- 3) 合并到文档 ----------
    all_ids = set(vec_score) | set(fts_score)
    if not all_ids:
        print("[]" if args.json else "没有命中。")
        return

    vmax = max([vec_score.get(i, 0.0) for i in all_ids]) or 1.0
    fmax = max([fts_score.get(i, 0.0) for i in all_ids]) or 1.0

    ph = ",".join("?" * len(all_ids))
    meta = {}
    for r in con.execute(
        f"""SELECT c.rowid AS rid, c.doc_id, c.seq, c.text, d.title, d.kind,
                   d.created_at, d.summary, d.n_chars,d.scope,d.scope_known,d.memory_layer,d.revision,d.source_ref,
                   d.importance,d.access_count,d.last_access_at
            FROM chunks c JOIN docs d ON d.id = c.doc_id WHERE c.rowid IN ({ph})""",
        tuple(all_ids),
    ).fetchall():
        meta[int(r["rid"])] = r

    best = {}
    now = time.time()
    for rid in all_ids:
        v = vec_score.get(rid, 0.0) / vmax
        f = fts_score.get(rid, 0.0) / fmax
        base = W_VEC * v + W_FTS * f
        m = meta.get(rid)
        if not m:
            continue
        if args.kind and m["kind"] != args.kind:
            continue
        doc = m["doc_id"]
        # 时间衰减只改排序，不改准入：base 保留原始相关性，score 才是衰减后的排序分。
        # 如果直接拿衰减分过 min_score 阈值，所有老记忆都会被打穿（阈值恰好等于分数上限）。
        weight = decay.age_weight_of(dict(m), now=now)
        sc = base * weight
        cur = best.get(doc)
        if cur is None or sc > cur["score"]:
            best[doc] = {
                "id": doc, "title": m["title"], "kind": m["kind"],
                "created": m["created_at"], "score": sc, "base": base, "decay": weight,
                "scope":m['scope'],"scope_known":m['scope_known'],"memory_layer":m['memory_layer'],"revision":m['revision'],"source_ref":m['source_ref'],
                "vec": round(vec_score.get(rid, 0.0), 4),
                "fts": round(fts_score.get(rid, 0.0), 4),
                "seq": m["seq"],
                "snippet": (m["summary"] or m["text"] or "").replace("\n", " ")[:180],
                "n_chars": m["n_chars"],
            }

    out = sorted(best.values(), key=lambda x: -x["score"])[: args.k]

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    print(f"\n查询: {args.query}")
    print(f"候选分块 {len(all_ids)}（向量 {len(vec_score)} / 关键词 {len(fts_score)}）→ 文档 {len(best)}\n")
    for i, r in enumerate(out, 1):
        extra = f"  [v={r['vec']:.3f} f={r['fts']:.3f} base={r['base']:.3f} decay={r['decay']:.3f}]" if args.explain else ""
        print(f"{i:2d}. [{r['score']:.3f}] {r['title']}  ({r['kind']}, {r['created']}){extra}")
        print(f"    {r['snippet']}")
        print(f"    {r['id']}")
        print()
    con.close()


if __name__ == "__main__":
    main()
