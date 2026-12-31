#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""顺手写 —— 助手在对话里判断"这条值得记"，用这个工具落盘。

为什么不用手写 JSON：
  收件箱是 JSONL，一行一条。手写容易出现引号/换行/逗号错误，一条坏行会污染整批。
  这个工具做三件事：校验 → 查重 → 原子追加，坏数据进不来。

用法：
    python remember.py --kind preferences --title "说话要可爱" \
        --summary "用户希望助手语气可爱活泼" --importance 5

    # 带 7B 预筛（二次意见，只看不拦，除非 --strict）
    python remember.py ... --verify

    # 写完立刻入库（否则等 write.py 批量处理）
    python remember.py ... --now

退出码：
  0 成功
  2 参数/校验失败
  3 判定为重复
  4 预筛判为不该记（仅 --strict 时）
  5 写入失败
"""
from portable_paths import MEMORY_HOME
from queue_io import append_records
import argparse
import json
import re
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = MEMORY_HOME
DB = ROOT / "selfmem.db"
INBOX = ROOT / "shadow" / "inbox"
OPS_FILE = INBOX / "ops.jsonl"
NOTMEM = ROOT / "shadow" / "not-remembered.jsonl"
NODE = "node"
CLASSIFY = Path(__file__).resolve().parent / "shadow-plugin" / "classify.mjs"

ALLOWED_KINDS = {"events", "preferences", "entities"}
TITLE_MAX = 40
SUMMARY_MAX = 160


def fail(code, msg):
    print(f"✗ {msg}", file=sys.stderr)
    return code


def classify(text):
    """调用 7B 做二次判断（快速预筛）。失败则返回 None，不阻断主流程。"""
    if not CLASSIFY.exists():
        return None
    try:
        r = subprocess.run(
            [NODE, str(CLASSIFY), text],
            capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        if r.returncode != 0:
            return None
        d = json.loads(r.stdout.strip().splitlines()[-1])
        return d
    except Exception:
        return None


def existing_titles():
    try:
        con = sqlite3.connect(DB)
        rows = con.execute("SELECT title FROM docs").fetchall()
        con.close()
        return {re.sub(r"\s+", "", (r[0] or "")).lower() for r in rows}
    except Exception:
        return set()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", required=True, choices=sorted(ALLOWED_KINDS))
    ap.add_argument("--title", required=True)
    ap.add_argument("--summary", required=True)
    ap.add_argument("--body", default="")
    ap.add_argument("--importance", type=int, default=3)
    ap.add_argument("--tags", default="")
    ap.add_argument("--verify", action="store_true", help="用 7B 做二次判断")
    ap.add_argument("--strict", action="store_true", help="预筛说不记就真的不记")
    ap.add_argument("--force", action="store_true", help="跳过查重")
    ap.add_argument("--now", action="store_true", help="写完立刻跑 write.py 入库")
    args = ap.parse_args()

    title = args.title.strip()
    summary = args.summary.strip()
    body = (args.body or "").strip() or summary

    if not title:
        return fail(2, "title 不能为空")
    if len(title) > TITLE_MAX:
        return fail(2, f"title 过长（{len(title)} > {TITLE_MAX}）")
    if not summary:
        return fail(2, "summary 不能为空")
    if len(summary) > SUMMARY_MAX:
        return fail(2, f"summary 过长（{len(summary)} > {SUMMARY_MAX}）")
    if not (1 <= args.importance <= 5):
        return fail(2, f"importance 越界（{args.importance}）")

    # 查重：标题规范化后是否已存在
    key = re.sub(r"\s+", "", title).lower()
    if not args.force and key in existing_titles():
        return fail(3, f"库里已有同名记忆：{title}")

    # 7B 二次判断
    verdict = None
    if args.verify:
        verdict = classify(f"{title}\n{summary}")
        if verdict:
            ok = verdict.get("record")
            print(
                f"  预筛(7B): record={ok} kind={verdict.get('kind')} "
                f"理由={verdict.get('reason', '')[:50]}"
            )
            if ok is False and args.strict:
                INBOX.parent.mkdir(parents=True, exist_ok=True)
                with NOTMEM.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({
                        "ts": datetime.now().isoformat(), "stage": "classifier",
                        "text": f"{title} / {summary}",
                        "reason": verdict.get("reason", ""),
                    }, ensure_ascii=False) + "\n")
                return fail(4, "预筛判定不值得记（--strict 已拦截）")

    op = {
        "op": "ADD",
        "kind": args.kind,
        "title": title,
        "summary": summary,
        "body": body,
        "importance": args.importance,
        "tags": [t.strip() for t in args.tags.split(",") if t.strip()],
    }
    record = {
        "ts": datetime.now().isoformat(),
        "source": "agent",
        "op": op,
    }
    if verdict:
        record["classifier"] = {"record": verdict.get("record"), "reason": verdict.get("reason")}

    INBOX.mkdir(parents=True, exist_ok=True)
    try:
        append_records(OPS_FILE,[record])
    except Exception as e:
        return fail(5, f"写入失败: {e}")

    print(f"✓ 已入收件箱  [{args.kind} imp={args.importance}] {title}")
    print(f"  {summary[:70]}")

    if args.now:
        print("\n— 立刻入库 —")
        r = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("write.py"))],
            capture_output=True, text=True, encoding="utf-8",
        )
        out = (r.stdout or "").strip().splitlines()
        for line in out[-8:]:
            print("  " + line)
        if r.returncode != 0:
            return fail(5, f"write.py 失败: {(r.stderr or '')[:200]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())