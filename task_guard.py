# -*- coding: utf-8 -*-
"""
星辉核心任务守护与状态锁 (Task Guard)
- 在代码和系统架构层面确保：正在执行繁重任务（写作业、跑代码、生成文档）时，闲聊绝不打扰。
- 任务执行期间进入的闲聊自动存入缓冲队列（优先执行任务，任务完成后再回头聊天）。
- 只有发起任务的人撤回了对应的消息，程序才会在底层中断并取消任务。
"""
from __future__ import annotations

import xh_config as xc

import json
import os
import sys
import threading
import time
from xinghui_io import save_json, state_lock

BASE_DIR = str(xc.ROOT)
DATA_DIR = os.path.join(BASE_DIR, "data")
TASK_LOCK_FILE = os.path.join(DATA_DIR, "active_task.json")
BUFFERED_CHATS_FILE = os.path.join(DATA_DIR, "task_buffered_chats.jsonl")
RECALLED_IDS_FILE = os.path.join(DATA_DIR, "recalled_ids.json")
DEFAULT_TIMEOUT_SEC = 900  # 任务最长锁定期 15 分钟，超时自动解开防死锁
_guard_lock = threading.Lock()


def mark_message_recalled(msg_id: int | None) -> None:
    if not msg_id:
        return
    os.makedirs(DATA_DIR, exist_ok=True)
    with _guard_lock:
        recalled = []
        if os.path.exists(RECALLED_IDS_FILE):
            try:
                with open(RECALLED_IDS_FILE, "r", encoding="utf-8") as f:
                    recalled = [int(mid) for mid in json.load(f)]
            except (OSError, ValueError, TypeError):
                pass
        # 保留最新 500 条，重复通知不会挤掉其他记录。跨进程读取永远看到完整的文件。
        mid = int(msg_id)
        recalled = [old for old in recalled if old != mid][-499:] + [mid]
        tmp = f"{RECALLED_IDS_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(recalled, f)
            os.replace(tmp, RECALLED_IDS_FILE)
        except OSError as exc:
            print(f"[撤回记录写入失败] {exc}", flush=True)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def is_message_recalled(msg_id: int | None) -> bool:
    if not msg_id:
        return False
    if not os.path.exists(RECALLED_IDS_FILE):
        return False
    try:
        with open(RECALLED_IDS_FILE, "r", encoding="utf-8") as f:
            recalled = set(json.load(f))
        return int(msg_id) in recalled
    except Exception:
        return False


def get_active_task() -> dict | None:
    if not os.path.exists(TASK_LOCK_FILE):
        return None
    try:
        with open(TASK_LOCK_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not data or not data.get("running"):
            return None
        start_ts = float(data.get("start_ts", 0))
        ttl_sec = float(data.get("ttl_sec", DEFAULT_TIMEOUT_SEC))
        if time.time() - start_ts > ttl_sec:
            clear_active_task(expected_start=start_ts)
            return None
        return data
    except Exception:
        return None


def set_active_task(msg_id: int | None, user_id: int, group_id: int | None, desc: str, ttl_sec: float = DEFAULT_TIMEOUT_SEC) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    payload = {
        "running": True,
        "msg_id": msg_id,
        "initiator_qq": user_id,
        "group_id": group_id,
        "desc": desc,
        "start_ts": time.time(),
        "ttl_sec": float(ttl_sec),
    }
    with state_lock(TASK_LOCK_FILE):
        save_json(TASK_LOCK_FILE, payload)
    print(f"[任务锁激活] 任务已锁定({int(ttl_sec)}s): {desc} (发起者: {user_id}, msg_id: {msg_id})", flush=True)


def buffer_chat_message(data: dict) -> None:
    """在任务期间将消息暂存到队列，等任务做完后**一次性合并**处理。

    上限 MAX_BUFFERED 条：超了就丢最老的，宁可少攒也不让队列变成一坨。
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    item = {
        "ts": time.time(),
        "data": data,
    }
    MAX_BUFFERED = 8
    with _guard_lock:
        existing: list[dict] = []
        try:
            with open(BUFFERED_CHATS_FILE, "r", encoding="utf-8") as f:
                for ln in f:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        existing.append(json.loads(ln))
                    except Exception:
                        continue
        except FileNotFoundError:
            existing = []
        existing.append(item)
        if len(existing) > MAX_BUFFERED:
            existing = existing[-MAX_BUFFERED:]
        with open(BUFFERED_CHATS_FILE, "w", encoding="utf-8") as f:
            for it in existing:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
    user_id = data.get("user_id")
    raw_msg = (data.get("raw_message") or "")[:50]
    print(f"[任务优先暂存] 任务执行中，{user_id} 的消息已进缓冲队列（当前 {len(existing)} 条）: {raw_msg}", flush=True)


def pop_all_buffered_chats() -> list[dict]:
    """取出并清空所有在任务期间暂存的闲聊消息。"""
    if not os.path.exists(BUFFERED_CHATS_FILE):
        return []
    with _guard_lock:
        chats = []
        try:
            with open(BUFFERED_CHATS_FILE, "r", encoding="utf-8") as f:
                for ln in f:
                    ln = ln.strip()
                    if ln:
                        try:
                            chats.append(json.loads(ln))
                        except Exception:
                            pass
            # 清空文件
            with open(BUFFERED_CHATS_FILE, "w", encoding="utf-8") as f:
                pass
        except Exception:
            pass
        return chats


def clear_active_task(*, source_ids=None, route_key: str | None = None,
                      expected_start: float | None = None) -> bool:
    """显式管理操作可无条件清除。回复按来源和路由释放，过期或撤回只释放原任务。"""
    try:
        with state_lock(TASK_LOCK_FILE):
            with open(TASK_LOCK_FILE, "r", encoding="utf-8") as f:
                prev = json.load(f)
            if not isinstance(prev, dict) or not prev.get("running"):
                return False
            if expected_start is not None and prev.get("start_ts") != expected_start:
                return False
            if source_ids is not None or route_key is not None:
                gid = prev.get("group_id")
                owner_route = f"group_{gid}" if gid else f"private_{prev.get('initiator_qq')}"
                if route_key != owner_route or not source_ids or prev.get("msg_id") is None:
                    return False
                if int(prev["msg_id"]) not in source_ids:
                    return False
            payload = {"running": False}
            for k in ("initiator_qq", "start_ts", "ttl_sec", "group_id"):
                if k in prev:
                    payload[k] = prev[k]
            save_json(TASK_LOCK_FILE, payload)
        print("[任务锁释放] 当前任务已完成或重置", flush=True)
        return True
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as exc:
        print(f"[任务锁释放跳过] {type(exc).__name__}", flush=True)
        return False


def check_and_handle_recall(recalled_msg_id: int, user_id: int) -> tuple[bool, dict | None]:
    """如果被撤回的消息刚好是当前正在执行任务的发起消息，且由同一人撤回，返回 (True, task) 并释放锁。"""
    mark_message_recalled(recalled_msg_id)
    task = get_active_task()
    if not task:
        return False, None
    active_msg_id = task.get("msg_id")
    initiator_qq = task.get("initiator_qq")

    if active_msg_id and int(active_msg_id) == int(recalled_msg_id):
        if user_id == 0 or user_id == initiator_qq:
            print(f"[任务强行终止] 发起人 {initiator_qq} 撤回了任务消息 {active_msg_id}！程序级强行终止任务！", flush=True)
            clear_active_task(expected_start=task.get("start_ts"))
            return True, task
    return False, None


def is_task_busy() -> bool:
    return get_active_task() is not None


if __name__ == "__main__":
    if len(sys.argv) > 1:
        cmd = sys.argv[1].lower()
        if cmd == "start":
            mid = int(sys.argv[2]) if len(sys.argv) > 2 else 0
            uid = int(sys.argv[3]) if len(sys.argv) > 3 else 0
            gid = int(sys.argv[4]) if len(sys.argv) > 4 else None
            tdesc = sys.argv[5] if len(sys.argv) > 5 else "执行任务中"
            set_active_task(mid, uid, gid, tdesc)
        elif cmd in ("done", "clear", "finish"):
            clear_active_task()
        elif cmd == "status":
            t = get_active_task()
            print(json.dumps(t, ensure_ascii=False, indent=2) if t else "idle")
