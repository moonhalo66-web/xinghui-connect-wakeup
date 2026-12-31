"""本地 JSON / JSONL 状态更新。锁定独立文件，替换数据文件时锁仍有效。"""
from __future__ import annotations

import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock


def state_lock(path: str, *, timeout: float = 10) -> FileLock:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    return FileLock(f"{path}.lock", timeout=timeout)


def atomic_write(path: str, content: bytes) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=parent, prefix=os.path.basename(path) + ".",
                                     suffix=".tmp", delete=False) as tmp:
        try:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            os.unlink(tmp.name)
            raise
    try:
        for n in range(6):
            try:
                os.replace(tmp.name, path)
                break
            except PermissionError:  # Windows 上其他只读进程可能短暂持有句柄
                if n == 5:
                    raise
                time.sleep(0.02 * (n + 1))
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def save_json(path: str, value) -> None:
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))


@contextmanager
def pending_batch(path: str):
    """短锁读取快照和确认。网络调用期间允许其他线程或进程追加新记录。

    调用方只把已成功的记录引用加入 delivered。按对象标识区分内容完全相同的两条消息。
    未识别的行保留原字节。外层补发锁防止两个消费者同时处理同一批。
    """
    with state_lock(path):
        try:
            snapshot = Path(path).read_bytes()
        except FileNotFoundError:
            snapshot = b""
    rows = []
    records = []
    for raw in snapshot.splitlines(keepends=True):
        try:
            rec = json.loads(raw)
            if not isinstance(rec, dict) or not isinstance(rec.get("payload"), str):
                rec = None
        except (ValueError, UnicodeError):
            rec = None
        rows.append((raw, rec))
        if rec is not None:
            records.append(rec)
    delivered = []
    try:
        yield records, delivered
    finally:
        if delivered:
            done = {id(r) for r in delivered}
            remaining = b"".join(raw for raw, record in rows if id(record) not in done)
            with state_lock(path):
                latest = Path(path).read_bytes()
                if not latest.startswith(snapshot):
                    raise RuntimeError("待办队列已被其他程序重写，保留现有文件，不覆盖")
                atomic_write(path, remaining + latest[len(snapshot):])
