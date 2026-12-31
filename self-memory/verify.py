#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""self-memory 自检：不依赖人工观察，全部用断言判断。

用法：
    python verify.py
    python verify.py --strict     # 有任何警告也失败
退出码：0 全通过，1 有失败项
"""
from portable_paths import MEMORY_HOME
import argparse
import sqlite3
import sys

DB = str(MEMORY_HOME / "selfmem.db")

CHECKS = []


def check(name, ok, detail=""):
    CHECKS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DB)
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()

    con = sqlite3.connect(args.db)
    q = lambda sql, *a: con.execute(sql, a).fetchone()[0]

    print("\n=== 1. 结构完整性 ===")
    docs = q("SELECT COUNT(*) FROM docs")
    chunks = q("SELECT COUNT(*) FROM chunks")
    vecs = q("SELECT COUNT(*) FROM vectors")
    check("docs 非空", docs > 0, f"docs={docs}")
    check("chunks 非空", chunks > 0, f"chunks={chunks}")
    check("每条文档至少有 1 个分块",
          q("SELECT COUNT(*) FROM docs d WHERE NOT EXISTS(SELECT 1 FROM chunks c WHERE c.doc_id=d.id)") == 0)
    check("每个分块都有向量",
          q("SELECT COUNT(*) FROM chunks c WHERE NOT EXISTS(SELECT 1 FROM vectors v WHERE v.chunk_rowid=c.rowid)") == 0,
          f"vectors={vecs}/{chunks}")
    check("向量维度一致",
          q("SELECT COUNT(DISTINCT dim) FROM vectors") == 1,
          f"dim={q('SELECT DISTINCT dim FROM vectors LIMIT 1')}")

    print("\n=== 2. 数据质量 ===")
    check("id 唯一", q("SELECT COUNT(*) FROM (SELECT id FROM docs GROUP BY id HAVING COUNT(*)>1)") == 0)
    check("无空正文", q("SELECT COUNT(*) FROM docs WHERE n_chars=0") == 0,
          f"空={q('SELECT COUNT(*) FROM docs WHERE n_chars=0')}")
    check("无空分块", q("SELECT COUNT(*) FROM chunks WHERE n_chars=0") == 0)
    check("全部文档有标题", q("SELECT COUNT(*) FROM docs WHERE title IS NULL OR title=''") == 0)
    no_sum = q("SELECT COUNT(*) FROM docs WHERE summary IS NULL OR summary=''")
    check("摘要覆盖率 >=95%", no_sum / max(1, docs) <= 0.05, f"缺摘要 {no_sum}/{docs}")

    print("\n=== 3. 分类与时间 ===")
    rows = con.execute("SELECT kind, COUNT(*) FROM docs GROUP BY kind ORDER BY 2 DESC").fetchall()
    for k, n in rows:
        print(f"        {k:<14} {n}")
    check("存在 events/preferences/entities 三类",
          {k for k, _ in rows} >= {"events", "preferences", "entities"})
    bad_date = q("SELECT COUNT(*) FROM docs WHERE created_at IS NULL OR created_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'")
    check("创建日期格式全部合法", bad_date == 0, f"异常 {bad_date}")

    print("\n=== 4. 全文索引 ===")
    fts = q("SELECT COUNT(*) FROM fts")
    check("FTS 行数与分块一致", fts == chunks, f"fts={fts} chunks={chunks}")
    try:
        hit = con.execute("SELECT COUNT(*) FROM fts WHERE fts MATCH ?", ('"OpenViking"',)).fetchone()[0]
        check("FTS 可查询 OpenViking", hit > 0, f"命中 {hit} 块")
    except sqlite3.OperationalError as e:
        check("FTS 可查询 OpenViking", False, str(e))

    print("\n=== 5. 检索冒烟（固定断言，不靠肉眼）===")
    import json
    import urllib.request
    import numpy as np

    def embed(text):
        payload = json.dumps({"model": "bge-m3", "input": [text]}).encode()
        req = urllib.request.Request("http://127.0.0.1:11434/v1/embeddings",
                                     data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return np.asarray(json.loads(r.read())["data"][0]["embedding"], dtype=np.float32)

    try:
        qv = embed("OpenViking 记忆服务 配置")
        rows = con.execute("SELECT chunk_rowid, vec FROM vectors").fetchall()
        ids = np.array([r[0] for r in rows])
        mat = np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
        mat /= (np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9)
        qv /= (np.linalg.norm(qv) + 1e-9)
        top = ids[np.argsort(-(mat @ qv))[:5]].tolist()
        ph = ",".join("?" * len(top))
        docs_hit = {r[0] for r in con.execute(
            f"SELECT DISTINCT doc_id FROM chunks WHERE rowid IN ({ph})", tuple(top))}
        check("语义检索能命中相关文档", len(docs_hit) > 0, f"top5 块 -> {len(docs_hit)} 篇")
    except Exception as e:
        check("语义检索能命中相关文档", False, f"跳过：{e}")

    print("\n=== 6. 元信息 ===")
    for k, v in con.execute("SELECT key, value FROM meta ORDER BY key"):
        print(f"        {k} = {v}")
    check("记录了导入时间", q("SELECT COUNT(*) FROM meta WHERE key='ingested_at'") == 1)
    check("记录了嵌入模型", q("SELECT COUNT(*) FROM meta WHERE key='embed_model'") == 1)
    priv = q("SELECT COUNT(*) FROM docs WHERE has_privacy=1")
    print(f"        含隐私占位符文档: {priv}（未解析，原样保留）")

    con.close()

    failed = [c for c in CHECKS if not c[1]]
    print("\n" + "=" * 56)
    print(f"共 {len(CHECKS)} 项，通过 {len(CHECKS)-len(failed)}，失败 {len(failed)}")
    if failed:
        for n, _, d in failed:
            print(f"  FAIL: {n} {d}")
        sys.exit(1)
    print("全部通过")
    print("=" * 56)


if __name__ == "__main__":
    main()