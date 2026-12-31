#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""写入链路：收件箱 ops → 校验 → 查重 → 入库 → 增量嵌入 → 同步导出。

设计原则：
  1. 只处理收件箱，不碰旧数据（viking:// 导入的记忆原样保留）
  2. 写前查重：与库里最相似的记忆比，超过阈值就判为重复，不重复写
  3. 写入用 self:// 命名空间，与 viking:// 明确分开，来源一目了然
  4. 原子性：一条 op 失败不影响其它；成功后把 inbox 记录移到 processed
  5. provenance 只放元数据，不写进正文（保持内容中立）

用法：
    python write.py --dry-run     # 只报告会写什么，不落库
    python write.py               # 真正写入
"""
from portable_paths import MEMORY_HOME
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import urllib.request
from datetime import date, datetime
from pathlib import Path

import numpy as np
from queue_io import FileLock
from memory_store import migrate, metadata, snapshot, utcnow

# 被 Node/计划任务等以非 UTF-8 控制台拉起时，打印中文/符号会抛
# UnicodeEncodeError 并把整次运行判成失败（数据其实已写入）。统一改成 UTF-8。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEFAULT_ROOT = MEMORY_HOME

# 路径在 main() 里按 --root / SELF_MEMORY_ROOT 解析（测试要能完全隔离，
# 只换端口不换路径 → 测的还是真库，这个坑 GPT 评审专门点过）
ROOT = DEFAULT_ROOT
DB = str(ROOT / "selfmem.db")
INBOX = ROOT / "shadow" / "inbox"
OPS_FILE = INBOX / "ops.jsonl"
PROCESSING = INBOX / "processing"
PROCESSED = INBOX / "processed"
CONSUME_LOCK = PROCESSING / ".consume.lock"
_consumer_guard = None
OLLAMA = os.environ.get("SELF_MEMORY_OLLAMA_URL", "http://127.0.0.1:11434/v1/embeddings")
EMBED_MODEL = "bge-m3"

# 与检索侧一致的权重/阈值
DEDUP_SIM = 0.92          # 相似度超过它就判为重复
TITLE_MAX = 40
SUMMARY_MAX = 160
ALLOWED_KINDS = {"events", "preferences", "entities", "system"}


def embed(texts):
    payload = json.dumps({"model": EMBED_MODEL, "input": texts}).encode()
    req = urllib.request.Request(OLLAMA, data=payload,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return [np.asarray(d["embedding"], dtype=np.float32)
                for d in json.loads(r.read())["data"]]


def chunk_text(body, target=1200):
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if not paras:
        return [body] if body.strip() else []
    out, cur, n = [], [], 0
    for p in paras:
        if n + len(p) > target and cur:
            out.append("\n\n".join(cur))
            cur, n = cur[-1:], len(cur[-1]) if cur[-1:] else 0
        cur.append(p)
        n += len(p)
    if cur:
        out.append("\n\n".join(cur))
    return out


def slugify(s, maxlen=60):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(s or "")).strip().strip(".")
    s = re.sub(r"\s+", " ", s)
    return (s or "untitled")[:maxlen]


def ensure_schema(con):
    """补上写入需要的列（幂等，重复执行安全）"""
    migrate(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(docs)")}
    for name, decl in [
        ("importance", "INTEGER"),
        ("tags", "TEXT"),
        ("provenance", "TEXT"),
    ]:
        if name not in cols:
            con.execute(f"ALTER TABLE docs ADD COLUMN {name} {decl}")
    con.execute("""CREATE TABLE IF NOT EXISTS write_receipts (
        op_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, status TEXT NOT NULL,
        doc_id TEXT, detail TEXT, committed_at TEXT NOT NULL)""")
    con.commit()


def operation_hash(raw):
    return hashlib.sha256(json.dumps(raw, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def receipt(con, op_id, payload_hash, status, doc_id=None, detail=None):
    """Call in the same transaction as the corresponding document change."""
    if op_id:
        con.execute("INSERT INTO write_receipts VALUES(?,?,?,?,?,?)",
                    (op_id, payload_hash, status, doc_id, detail, datetime.now().isoformat()))

def resolve_candidate(con,rec,doc_id):
    if rec['candidate_id']:
        changed=con.execute("UPDATE memory_candidates SET status='approved',doc_id=?,resolved_at=? WHERE candidate_id=? AND status='pending'",(doc_id,utcnow(),rec['candidate_id'])).rowcount
        if not changed:raise ValueError('Candidate already resolved')


def checked_vectors(texts):
    vecs = embed(texts)
    if len(vecs) != len(texts):
        raise ValueError("Embedding count does not match the chunks")
    for vec in vecs:
        if vec.ndim != 1 or not vec.size or not np.isfinite(vec).all() or not np.linalg.norm(vec):
            raise ValueError("Invalid embedding vector")
        if vec.size != vecs[0].size:
            raise ValueError("Mixed embedding dimensions in one batch")
    return vecs


def load_index(con, rec=None):
    """载入全部向量，用于查重"""
    sql="SELECT v.chunk_rowid,c.doc_id,v.dim,v.vec FROM vectors v JOIN chunks c ON c.rowid=v.chunk_rowid JOIN docs d ON d.id=c.doc_id"
    args=[]
    if rec:
        sql+=" WHERE d.scope=? AND d.memory_layer=? AND d.kind=? AND d.status='active' AND (d.expires_at IS NULL OR d.expires_at>?)"
        args=[rec['scope'],rec['memory_layer'],rec['kind'],utcnow()]
    rows = con.execute(sql,args).fetchall()
    if not rows:
        return None, None, None
    dim = rows[0][2]
    ids = [r[1] for r in rows]
    mat = np.stack([np.frombuffer(r[3], dtype=np.float32) for r in rows])
    mat /= (np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9)
    return ids, mat, dim


def best_duplicate(con, doc_id_vec, ids, mat):
    """返回与目标最相似的已有 (doc_id, sim)"""
    if mat is None:
        return None, 0.0
    v = doc_id_vec / (np.linalg.norm(doc_id_vec) + 1e-9)
    sims = mat @ v
    i = int(np.argmax(sims))
    return ids[i], float(sims[i])


def read_ops(path=None):
    """读一个批次文件。坏行不再静默丢弃——收集起来，由调用方落盘留存。"""
    path = Path(path or OPS_FILE)
    if not path.exists():
        return [], []
    out, bad = [], []
    for i, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        if not line.strip():
            continue
        line = line.lstrip("\ufeff")  # 有些工具写 UTF-8 带 BOM，别让它毁了第一行
        try:
            out.append(json.loads(line))
        except Exception as e:
            bad.append({"line": i, "raw": line[:500], "err": str(e)})
    return out, bad


# ── 收件箱轮换 ────────────────────────────────────────────────
# 旧实现：读整个 ops.jsonl → 处理 → 把整个文件 move 走。
# 处理期间别人追加的行会被一起移进 processed，却从没被处理过（静默丢数据）。
# 新实现：消费前先原子 rename 认领一个批次，之后新写入落进全新的 ops.jsonl。

def claim_batch(max_try=10):
    PROCESSING.mkdir(parents=True, exist_ok=True)
    with FileLock(INBOX/'.queue.lock'):
        if not OPS_FILE.exists():return None
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
        batch = PROCESSING / f"batch-{stamp}.jsonl"
        os.replace(OPS_FILE,batch)
        return batch


def archive_batch(batch):
    try:
        PROCESSED.mkdir(parents=True, exist_ok=True)
        shutil.move(str(batch), str(PROCESSED / batch.name))
    except Exception as e:
        print(f"  ! 批次归档失败（可手工重跑）: {e}")


def dump_bad(batch, bad):
    """坏行留档：不再 'except: continue' 一口气吞掉"""
    if not bad:
        return
    p = batch.with_name(f"bad-{batch.name}")
    with p.open("w", encoding="utf-8") as f:
        for b in bad:
            f.write(json.dumps(b, ensure_ascii=False) + "\n")
    print(f"  ! {len(bad)} 行 JSON 解析失败，已留存 {p.name}")


# ── 单消费者锁（跨进程，防止两个 write.py 抢同一批）────────────

def acquire_consumer_lock():
    global _consumer_guard
    try:
        _consumer_guard=FileLock(CONSUME_LOCK,timeout=0)
        _consumer_guard.__enter__()
        return True
    except (TimeoutError,OSError):
        _consumer_guard=None
        return False


def release_consumer_lock():
    global _consumer_guard
    if _consumer_guard:
        _consumer_guard.__exit__(None,None,None)
        _consumer_guard=None


def validate(op):
    k = str(op.get("op") or "").upper()
    if k not in ("ADD", "UPDATE"):
        return None, f"不支持的操作 {k or '(空)'}"
    kind = str(op.get("kind") or "").lower()
    if kind not in ALLOWED_KINDS:
        return None, f"kind 非法 {kind or '(空)'}"
    title = str(op.get("title") or "").strip()
    summary = str(op.get("summary") or "").strip()
    body = str(op.get("body") or "").strip() or summary
    if not title:
        return None, "缺 title"
    if len(title) > TITLE_MAX:
        return None, f"title 过长 {len(title)}"
    if not summary:
        return None, "缺 summary"
    if len(summary) > SUMMARY_MAX:
        return None, f"summary 过长 {len(summary)}"
    imp = int(op.get("importance") or 3)
    if imp < 1 or imp > 5:
        return None, f"importance 越界 {imp}"
    rec = {
        "op": k, "kind": kind, "title": title, "summary": summary, "body": body,
        "importance": imp,
        "tags": ",".join(op.get("tags") or []) if isinstance(op.get("tags"), list) else str(op.get("tags") or ""),
        "target": str(op.get("target") or "").strip(),
    }
    rec.update(metadata(op,kind))
    rec['expected_revision']=op.get('expected_revision')
    rec['candidate_id']=str(op.get('candidate_id') or '')
    rec['reason']=str(op.get('reason') or '用户纠错')[:300]
    return rec, None


def make_id(rec):
    d = date.today().isoformat()
    h = hashlib.sha256((rec["title"] + rec["summary"]+'|'+rec['scope']+'|'+rec['memory_layer']).encode("utf-8")).hexdigest()[:8]
    return f"self://user/default/memories/{rec['kind']}/{d}/{slugify(rec['title'])}-{h}.md"


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("SELF_MEMORY_ROOT", str(DEFAULT_ROOT)),
                    help="数据根目录（默认使用项目记忆目录；可用 SELF_MEMORY_ROOT 或本参数隔离测试）")
    ap.add_argument("--db", default=None, help="数据库路径（默认 <root>/selfmem.db）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--batch", help="只处理 processing 内指定批次，不消费共享收件箱")
    return ap.parse_args()


def apply_root(args):
    global ROOT, DB, INBOX, OPS_FILE, PROCESSING, PROCESSED, CONSUME_LOCK
    ROOT = Path(args.root)
    DB = args.db or str(ROOT / "selfmem.db")
    INBOX = ROOT / "shadow" / "inbox"
    OPS_FILE = INBOX / "ops.jsonl"
    PROCESSING = INBOX / "processing"
    PROCESSED = INBOX / "processed"
    CONSUME_LOCK = PROCESSING / ".consume.lock"
    args.db = DB


def run(args):
    # 先原子认领一个批次；认领之后新来的 op 落进全新的 ops.jsonl，
    # 不会被这次处理顺手归档掉
    requested = getattr(args, "batch", None)
    if requested:
        batch = Path(requested).resolve()
        if batch.parent != PROCESSING.resolve() or not batch.name.startswith("batch-") or batch.suffix != ".jsonl":
            raise ValueError("--batch must name a batch-*.jsonl file in this root's processing directory")
        if not batch.is_file():
            raise FileNotFoundError(batch)
    else:
        # Recover committed-but-not-archived or interrupted batches before new work.
        pending = sorted(PROCESSING.glob("batch-*.jsonl"))
        batch = pending[0] if pending else claim_batch()
    if batch is None:
        print("收件箱是空的，没有要写的东西。")
        return 0
    ops, bad_lines = read_ops(batch)
    dump_bad(batch, bad_lines)
    if not ops:
        print(f"本批没有可处理的 op（坏行 {len(bad_lines)}）：{batch.name}")
        return 0 if bad_lines else 0

    con = sqlite3.connect(args.db)
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA synchronous = FULL")
    ensure_schema(con)

    ids, mat, dim = load_index(con)
    global_dim=dim
    print(f"库内已有 {len(set(ids)) if ids else 0} 篇文档；待处理 op {len(ops)} 条\n")

    written, updated, dup, bad = [], [], [], []

    for item in ops:
        # 两种收件箱格式都要兼容：
        #   {"op":"ADD", ...}                     平铺（脚本/助手直接写）
        #   {"ts":..., "source":"http", "op":{...}}  服务包装
        op_field = item.get("op") if isinstance(item, dict) else None
        raw = op_field if isinstance(op_field, dict) else item
        op_id = str(item.get("op_id") or "") if isinstance(item, dict) else ""
        if op_id and not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", op_id):
            raise ValueError("Invalid op_id")
        payload_hash = operation_hash(raw)
        prior = con.execute("SELECT payload_hash,status,doc_id FROM write_receipts WHERE op_id=?", (op_id,)).fetchone() if op_id else None
        if prior:
            if prior[0] != payload_hash:
                raise ValueError("op_id payload conflict; refusing to overwrite the original receipt")
            print(f"  ↻ 已提交操作 {op_id}（{prior[1]}），不重复执行")
            continue
        try:
            rec, err = validate(raw)
        except (ValueError, TypeError, AttributeError) as e:
            rec, err = None, str(e)
        if err:
            bad.append((raw, err))
            print(f"  ✗ 拒绝：{err}")
            if not args.dry_run:
                receipt(con, op_id, payload_hash, "rejected", detail=err)
                con.commit()
            continue

        if rec["op"] == "UPDATE":
            if not rec["target"]:
                bad.append((raw, "UPDATE 缺 target"))
                if not args.dry_run:
                    receipt(con, op_id, payload_hash, "rejected", detail="UPDATE 缺 target")
                    con.commit()
                continue
            row = con.execute("SELECT id,revision FROM docs WHERE id=?", (rec["target"],)).fetchone()
            if not row:
                bad.append((raw, f"target 不存在 {rec['target']}"))
                print(f"  ✗ UPDATE 目标不存在：{rec['target'][:60]}")
                if not args.dry_run:
                    receipt(con, op_id, payload_hash, "rejected", detail="UPDATE target not found")
                    con.commit()
                continue
            if rec['expected_revision'] != row[1]:
                receipt(con,op_id,payload_hash,'conflict',detail='revision-conflict')
                con.commit();bad.append((raw,'revision-conflict'));continue
            if args.dry_run:
                print(f"  ○ 将更新：{rec['title']}")
                updated.append(rec["target"])
                continue
            chunks = chunk_text(f"# {rec['title']}\n{rec['body']}")
            vecs = checked_vectors(chunks) if chunks else []
            if dim and any(int(v.size) != dim for v in vecs):
                raise ValueError("Embedding dimension differs from the existing index")
            con.execute("BEGIN IMMEDIATE")
            current=con.execute("SELECT revision FROM docs WHERE id=?", (rec["target"],)).fetchone()
            if not current or current[0]!=rec['expected_revision']:
                con.rollback()
                receipt(con, op_id, payload_hash, "conflict", detail="revision-conflict")
                con.commit()
                bad.append((raw, "UPDATE target disappeared"))
                continue
            snapshot(con,rec['target'],'原版本')
            con.execute(
                "UPDATE docs SET kind=?,title=?, summary=?, body=?, n_chars=?, importance=?, tags=?, mtime=?, memory_layer=?,scope=?,scope_known=?,status=?,expires_at=?,source_ref=?,revision=revision+1 WHERE id=?",
                (rec['kind'],rec["title"], rec["summary"], rec["body"], len(rec["body"]), rec["importance"],
                 rec["tags"], time.time(),rec['memory_layer'],rec['scope'],rec['scope_known'],rec['status'],rec['expires_at'],rec['source_ref'], rec["target"]),
            )
            # 重建分块 + 向量
            con.execute("DELETE FROM chunks WHERE doc_id=?", (rec["target"],))
            for i, (ck, vec) in enumerate(zip(chunks, vecs)):
                cur = con.execute(
                    "INSERT INTO chunks(doc_id,seq,text,n_chars) VALUES(?,?,?,?)",
                    (rec["target"], i, ck, len(ck)),
                )
                con.execute(
                    "INSERT INTO vectors(chunk_rowid,model,dim,vec) VALUES(?,?,?,?)",
                    (cur.lastrowid, EMBED_MODEL, int(vec.shape[0]), vec.tobytes()),
                )
            receipt(con, op_id, payload_hash, "updated", rec["target"])
            snapshot(con,rec['target'],rec['reason'])
            if rec['candidate_id']:
                changed=con.execute("UPDATE memory_candidates SET status='approved',doc_id=?,resolved_at=? WHERE candidate_id=? AND status='pending'",(rec['target'],utcnow(),rec['candidate_id'])).rowcount
                if not changed:raise ValueError('Candidate already resolved')
            con.commit()
            ids, mat, dim = load_index(con)
            updated.append(rec["target"])
            print(f"  ✓ 已更新：{rec['title']}（{len(chunks)} 块）")
            continue

        # ADD：先查重
        ids,mat,dim=load_index(con,rec)
        probe = checked_vectors([rec["summary"] + "\n" + rec["body"][:800]])[0]
        dup_id, sim = best_duplicate(con, probe, ids, mat)
        if sim >= DEDUP_SIM and 'explicit-command' in rec['tags'] and not args.dry_run:
            prior=con.execute('SELECT summary,body FROM docs WHERE id=?',(dup_id,)).fetchone()
            if prior and (prior[0]!=rec['summary'] or prior[1]!=rec['body']):
                candidate_id=op_id or __import__('uuid').uuid4().hex
                candidate={**rec,'tags':rec['tags'].split(',')}
                candidate.pop('op',None)
                con.execute("INSERT OR IGNORE INTO memory_candidates(candidate_id,request_id,payload,quote,reason,conflict_ids,auto_ready,created_at) VALUES(?,?,?,?,?,?,0,?)",
                    (candidate_id,candidate_id,json.dumps(candidate,ensure_ascii=False),rec['body'],'明确记忆指令可能修订已有事实，需要选择更新目标',json.dumps([dup_id]),utcnow()))
                receipt(con,op_id,payload_hash,'needs_review',detail=candidate_id)
                con.commit()
                continue
        if sim >= DEDUP_SIM:
            dup.append((rec, dup_id, sim))
            print(f"  ⊘ 判为重复（{sim:.3f} ≈ {Path(dup_id).stem[:30]}）：{rec['title']}")
            if not args.dry_run:
                receipt(con, op_id, payload_hash, "duplicate", dup_id)
                resolve_candidate(con,rec,dup_id)
                con.commit()
            continue

        new_id = make_id(rec)
        if con.execute("SELECT 1 FROM docs WHERE id=?", (new_id,)).fetchone():
            dup.append((rec, new_id, 1.0))
            print(f"  ⊘ 同 id 已存在：{rec['title']}")
            if not args.dry_run:
                receipt(con, op_id, payload_hash, "duplicate", new_id)
                resolve_candidate(con,rec,new_id)
                con.commit()
            continue

        if args.dry_run:
            print(f"  ○ 将新增：{rec['title']}  [{rec['kind']} imp={rec['importance']}]  {new_id}")
            written.append(new_id)
            # dry-run 也要更新内存索引，否则同一批里的重复条目抓不出来
            if mat is not None:
                pv = probe / (np.linalg.norm(probe) + 1e-9)
                mat = np.vstack([mat, pv[None, :]])
                ids.append(new_id)
            continue

        # 分块正文必须带上标题，否则关键词检索永远搜不到（标题不在 body 里）
        chunks = chunk_text(f"# {rec['title']}\n{rec['body']}")
        vecs = checked_vectors(chunks)
        if (dim or global_dim) and any(int(v.size) != (dim or global_dim) for v in vecs):
            raise ValueError("Embedding dimension differs from the existing index")
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            """INSERT INTO docs(id,kind,subtype,title,summary,body,source_path,created_at,mtime,
                                n_chars,fields_json,has_privacy,importance,tags,provenance)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (new_id, rec["kind"], None, rec["title"], rec["summary"], rec["body"],
             "inbox", date.today().isoformat(), __import__("time").time(),
             len(rec["body"]), None, 0, rec["importance"], rec["tags"],
             json.dumps({"via": "inbox", "ts": date.today().isoformat()}, ensure_ascii=False)),
        )
        con.execute('UPDATE docs SET memory_layer=?,scope=?,scope_known=?,status=?,expires_at=?,source_ref=? WHERE id=?',
                    (rec['memory_layer'],rec['scope'],rec['scope_known'],rec['status'],rec['expires_at'],rec['source_ref'],new_id))
        for i, (ck, vec) in enumerate(zip(chunks, vecs)):
            cur = con.execute(
                "INSERT INTO chunks(doc_id,seq,text,n_chars) VALUES(?,?,?,?)",
                (new_id, i, ck, len(ck)),
            )
            con.execute(
                "INSERT INTO vectors(chunk_rowid,model,dim,vec) VALUES(?,?,?,?)",
                (cur.lastrowid, EMBED_MODEL, int(vec.shape[0]), vec.tobytes()),
            )
            # 顺带更新内存里的查重索引，避免同批写入互相重复
            if mat is not None:
                mat = np.vstack([mat, (vec / (np.linalg.norm(vec) + 1e-9))[None, :]])
                ids.append(new_id)
        receipt(con, op_id, payload_hash, "created", new_id)
        snapshot(con,new_id,'新增')
        if rec['candidate_id']:
            changed=con.execute("UPDATE memory_candidates SET status='approved',doc_id=?,resolved_at=? WHERE candidate_id=? AND status='pending'",(new_id,utcnow(),rec['candidate_id'])).rowcount
            if not changed:raise ValueError('Candidate already resolved')
        con.commit()
        # Includes the first document when the index was initially empty.
        ids, mat, dim = load_index(con)
        written.append(new_id)
        print(f"  ✓ 已新增：{rec['title']}（{len(chunks)} 块）")

    if not args.dry_run and (written or updated):
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                    ("last_write", __import__("time").strftime("%Y-%m-%d %H:%M:%S")))
        con.commit()

    # 归档：只归档本次认领的批次，绝不动新写入的 ops.jsonl
    if not args.dry_run:
        archive_batch(batch)
    elif args.dry_run:
        print(f"\n（dry-run：批次留在 {batch.name}，未归档）")

    con.execute("INSERT INTO fts(fts) VALUES('optimize')")
    con.commit()
    con.close()

    print("\n" + "=" * 56)
    print(f"新增 {len(written)}   更新 {len(updated)}   重复跳过 {len(dup)}   拒绝 {len(bad)}")
    if args.dry_run:
        print("（dry-run，未落库）")
    print("=" * 56)
    if (written or updated) and not args.dry_run:
        print("\n提示：建议接着跑一次 export.py 同步 markdown 镜像。")
    return 0


def main():
    args = parse_args()
    apply_root(args)  # 必须在拿锁之前：锁文件路径也依赖 root
    if not acquire_consumer_lock():
        print("已有写入实例在跑，本次退出（避免两个消费者抢同一批）")
        return 9
    try:
        return run(args)
    finally:
        release_consumer_lock()


if __name__ == "__main__":
    sys.exit(main())
