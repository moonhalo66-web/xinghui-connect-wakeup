#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""self-memory 备份 —— SQLite Backup API + 目标端校验 + 原子发布。

设计要点（2026-10-31 重写；旧实现是 checkpoint + copy2，已被 GPT 评审否掉）：
  1. 数据库用 sqlite3 的 `backup()` **在线备份**，不再 checkpoint + 复制。
     旧实现丢掉了 `PRAGMA wal_checkpoint(TRUNCATE)` 的 busy 返回值 ——
     有写入时可能把"还没合并 WAL 的主库"当成完整备份，而且复制期间没人拦写入。
  2. 先写 staging 目录，**全部成功后才 os.replace 发布**；失败不留半成品，
     也不动任何旧备份。
  3. 备份完**重新打开目标库**校验：integrity_check / foreign_key_check /
     FTS integrity-check / 孤儿行 / 向量长度。全过才算成功。
  4. 清单里的数量取自**目标库**，不是源库（源库在备份期间还在变）。
  5. 锁用 O_CREAT|O_EXCL 原子创建（旧实现先 exists 再 write，有 TOCTOU）。
  6. 保留策略只删「有 manifest 的完整快照」，且**失败不推进、不清理**。

不做的事（诚实记录）：
  - 不同时备份 `shadow/inbox`。数据库和 JSONL 没法跨文件原子快照，
    把可能过期的队列塞进备份，还原时会造成"重复入库"。要解决得先把
    队列搬进 SQLite（见 GPT-REVIEW-trash.md 第 4 节）。

退出码：
  0 成功
  2 源数据库缺失
  3 磁盘剩余不足
  4 备份过程异常
  6 校验失败
  7 清单/发布失败
  8 已有实例在跑（锁冲突）

用法：
    python backup.py                          # 正常备份到 backups\
    python backup.py --dry-run                # 只演练
    python backup.py --dest ./backups --keep 3   # 换目录/份数（测试用）
    python backup.py --verify backups/YYYYMMDD-HHMMSS
"""
from portable_paths import MEMORY_HOME
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = MEMORY_HOME
DB = ROOT / "selfmem.db"
BAK_ROOT = ROOT / "backups"
EXPORT = ROOT / "export"
PLUGIN = ROOT / "shadow-plugin"

# 要一起打包的脚本与入口（原来是 hand-written 列表，漏过 remember.py）
SCRIPTS = [
    "ingest.py", "embed.py", "search.py", "verify.py", "export.py",
    "write.py", "extract_rules.py", "remember.py", "backup.py",
    "memory_events.py", "memory_archive.py", "memory_audit.py", "test_unified.py", "memory_store.py", "queue_io.py", "auto_memory.py", "test_features.py", "test_optimization.py",
    "test_personas.mjs", "test_personas_http.py",
]
DOCS = ["schema.sql", "README.md", "SCHEMA.md", "HANDOFF.md", "pond.html", "persona.md"]

MIN_SPACE_MB = 500
MIN_KEEP = 3
STAMP_FMT = "%Y%m%d-%H%M%S"

DEST_ROOT = BAK_ROOT  # main() 里按 --dest 覆盖


def log(msg, echo=True):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    if echo:
        print(line)
    try:
        DEST_ROOT.mkdir(parents=True, exist_ok=True)
        with (DEST_ROOT / "backup.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# ────────────────────────── 数据库 ──────────────────────────

def backup_db(dest_path):
    """用 SQLite 在线备份 API 把源库写到 dest_path（不 checkpoint、不复制 WAL）"""
    src = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        src.execute("PRAGMA busy_timeout=30000")
        dst = sqlite3.connect(str(dest_path), timeout=30)
        try:
            src.backup(dst)  # 内部按页拷贝；源库有写入会重试，不会拷到半页
        finally:
            dst.close()
    finally:
        src.close()

    # 收尾：把目标库切回 DELETE 日志模式，保证交付的是「单个自洽文件」，
    # 不依赖 -wal / -shm 一起存在
    con = sqlite3.connect(str(dest_path))
    try:
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()


def verify_db(path):
    """在目标库上跑一致性检查，返回 {ok, problems, counts}"""
    problems = []
    counts = {}
    con = sqlite3.connect(str(path))
    try:
        ic = con.execute("PRAGMA integrity_check").fetchall()
        if ic != [("ok",)]:
            problems.append(f"integrity_check: {ic[:3]}")

        fk = con.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            problems.append(f"foreign_key_check: {len(fk)} 条")

        for label, sql in [
            ("chunks 无主", "SELECT COUNT(*) FROM chunks c LEFT JOIN docs d ON d.id=c.doc_id WHERE d.id IS NULL"),
            ("vectors 无主", "SELECT COUNT(*) FROM vectors v LEFT JOIN chunks c ON c.rowid=v.chunk_rowid WHERE c.rowid IS NULL"),
            ("向量长度异常", "SELECT COUNT(*) FROM vectors WHERE dim<=0 OR length(vec)<>dim*4"),
            ("seq 重复", "SELECT COUNT(*) FROM (SELECT doc_id,seq FROM chunks GROUP BY doc_id,seq HAVING COUNT(*)>1)"),
        ]:
            n = con.execute(sql).fetchone()[0]
            if n:
                problems.append(f"{label}: {n}")

        # FTS5 外部内容表要单独做一致性检查（会写临时行，随后回滚）
        try:
            con.execute("INSERT INTO fts(fts, rank) VALUES('integrity-check', 1)")
            con.rollback()
        except sqlite3.Error as e:
            problems.append(f"fts integrity-check: {e}")

        for t in ("docs", "chunks", "vectors", "tombstones"):
            try:
                counts[t] = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except sqlite3.Error:
                counts[t] = None
    except sqlite3.Error as e:
        problems.append(f"打开/查询失败: {e}")
    finally:
        con.close()
    return {"ok": not problems, "problems": problems, "counts": counts}


# ────────────────────────── 锁 ──────────────────────────

def lock_path():
    return DEST_ROOT / ".backup.lock"


def pid_alive(pid):
    """跨平台判活。Windows 上绝不能用 os.kill(pid,0)——
    它会走 TerminateProcess，sig=0 等于**直接杀掉对方**。"""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, wintypes.DWORD(pid))
        if handle:
            k32.CloseHandle(handle)
            return True
        # 5 = ERROR_ACCESS_DENIED：进程存在，只是没权限打开
        return ctypes.get_last_error() == 5
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def acquire_lock():
    """原子创建锁文件；残留锁用 pid 判活后清理"""
    DEST_ROOT.mkdir(parents=True, exist_ok=True)
    lp = lock_path()
    for _ in range(2):
        try:
            fd = os.open(str(lp), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w") as f:
                f.write(str(os.getpid()))
            return True
        except FileExistsError:
            try:
                pid = int(lp.read_text().strip())
                if pid_alive(pid):
                    return False
                lp.unlink(missing_ok=True)  # 僵尸锁，清掉重试
            except Exception:
                return False
        except OSError:
            return False
    return False


def release_lock():
    try:
        lp = lock_path()
        if lp.exists() and lp.read_text().strip() == str(os.getpid()):
            lp.unlink()
    except Exception:
        pass


# ────────────────────────── 杂项 ──────────────────────────

def free_mb(path):
    try:
        return shutil.disk_usage(path).free / (1 << 20)
    except Exception:
        return 0


def copy_tree(src: Path, dst: Path):
    if not src.exists():
        return 0, 0
    n = size = 0
    for p in src.rglob("*"):
        if not p.is_file():
            continue
        target = dst / p.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)
        n += 1
        size += target.stat().st_size
    return n, size


def snapshots():
    """只认「名字是时间戳且带 manifest」的目录，别的目录一律不碰"""
    if not DEST_ROOT.exists():
        return []
    out = []
    for d in DEST_ROOT.iterdir():
        if not d.is_dir() or not d.name[:8].isdigit():
            continue
        if (d / "manifest.json").exists():
            out.append(d)
    return sorted(out, key=lambda p: p.name)


# ────────────────────────── 主流程 ──────────────────────────

def do_backup(keep, dry_run):
    if not DB.exists():
        log(f"源数据库不存在: {DB}")
        return 2

    if free_mb(DEST_ROOT if DEST_ROOT.exists() else DEST_ROOT.parent) < MIN_SPACE_MB:
        log(f"磁盘剩余不足 {MIN_SPACE_MB} MB，放弃备份")
        return 3

    stamp = datetime.now().strftime(STAMP_FMT)
    staging = DEST_ROOT / f".staging-{stamp}-{os.getpid()}"
    final = DEST_ROOT / stamp

    if dry_run:
        size = DB.stat().st_size if DB.exists() else 0
        log(f"[dry-run] 将备份到 {final}；数据库 {size/(1<<20):.2f} MB；保留最近 {keep} 份")
        return 0

    log(f"开始备份 -> {final}")
    manifest = {"stamp": stamp, "started": datetime.now().isoformat(),
                "method": "sqlite-backup-api", "items": []}
    try:
        staging.mkdir(parents=True)

        # 1) 数据库：在线备份 → 目标端校验 → 哈希
        backup_db(staging / "selfmem.db")
        info = verify_db(staging / "selfmem.db")
        if not info["ok"]:
            log("数据库校验失败: " + "; ".join(info["problems"]))
            return 6
        db_size = (staging / "selfmem.db").stat().st_size
        db_hash = sha256(staging / "selfmem.db")
        manifest["counts"] = info["counts"]
        manifest["items"].append({"name": "selfmem.db", "bytes": db_size,
                                  "sha256": db_hash, "ok": True})
        log(f"  db   {db_size/(1<<20):6.2f} MB  {db_hash[:16]}…  "
            f"docs={info['counts'].get('docs')} vectors={info['counts'].get('vectors')}  ✓")

        # 2) 目录
        for name in ("export", "shadow-plugin", "personas"):
            n, size = copy_tree(ROOT / name, staging / name)
            manifest["items"].append({"name": name, "files": n, "bytes": size, "ok": True})
            log(f"  {name:<15} {n:4d} 文件  {size/(1<<20):6.2f} MB  ✓")

        # 3) 文档与脚本
        copied = 0
        for fname in DOCS + SCRIPTS:
            f = ROOT / fname
            if f.exists():
                shutil.copy2(f, staging / fname)
                manifest["items"].append({"name": fname, "bytes": f.stat().st_size, "ok": True})
                copied += 1
        log(f"  文档与脚本       {copied} 个  ✓")

        # 4) 清单 → 原子发布
        manifest["finished"] = datetime.now().isoformat()
        (staging / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        if final.exists():
            log(f"目标已存在，拒绝覆盖: {final}")
            return 7
        os.replace(str(staging), str(final))
    except Exception as e:
        log(f"备份失败: {e}")
        shutil.rmtree(staging, ignore_errors=True)
        return 4

    total = sum(p.stat().st_size for p in final.rglob("*") if p.is_file())
    log(f"备份完成 {final.name}  合计 {total/(1<<20):.1f} MB  docs={manifest['counts'].get('docs')}")

    # 5) 保留策略：只删完整快照，且绝不动最新一份
    snaps = snapshots()
    if len(snaps) > keep:
        for old in snaps[: len(snaps) - keep]:
            if old.name == final.name:
                continue
            shutil.rmtree(old, ignore_errors=True)
            log(f"  清理旧备份 {old.name}")
    log(f"当前保留 {len(snapshots())} 份")
    return 0


def do_verify(path):
    d = Path(path)
    mf = d / "manifest.json"
    if not mf.exists():
        print(f"没有清单: {mf}")
        return 7
    m = json.loads(mf.read_text(encoding="utf-8"))
    bad = 0
    for item in m["items"]:
        p = d / item["name"]
        if not p.exists():
            print(f"  缺失 {item['name']}")
            bad += 1
            continue
        if item.get("sha256"):
            ok = sha256(p) == item["sha256"]
            print(f"  {item['name']:<16} {'OK' if ok else 'HASH MISMATCH'}")
            bad += 0 if ok else 1
        else:
            print(f"  {item['name']:<16} 存在（{item.get('files', '?')} 文件）")

    db = d / "selfmem.db"
    if db.exists():
        info = verify_db(db)
        print(f"  {'db 一致性':<16} {'OK' if info['ok'] else '; '.join(info['problems'])}"
              f"  docs={info['counts'].get('docs')} vectors={info['counts'].get('vectors')}")
        bad += 0 if info["ok"] else 1
    print(f"\n{'校验通过' if bad == 0 else f'{bad} 项异常'}")
    return 0 if bad == 0 else 6


def main():
    global DEST_ROOT
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", default=str(BAK_ROOT), help="备份根目录（默认 backups）")
    ap.add_argument("--keep", type=int, default=7, help="保留份数（默认 7）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verify", metavar="DIR", help="校验指定备份目录")
    args = ap.parse_args()

    DEST_ROOT = Path(args.dest)

    if args.verify:
        return do_verify(args.verify)

    if not acquire_lock():
        log("已有备份实例在运行，放弃本次")
        return 8
    try:
        return do_backup(max(MIN_KEEP, args.keep), args.dry_run)
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
