#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""把 selfmem.db 导出成纯 markdown 目录 —— 任何人、任何工具、任何模型都能读。

这是"厂商中立"的地基：SQLite 是运行真源，Markdown 是可读镜像；memory_archive.py 提供完整恢复格式。
即使将来 SQLite 打不开、或者你想换系统，这些 .md 照样能用。

用法：
    python export.py                    # 导出到 项目记忆目录下的 export
    python export.py --out ./my-export # 指定输出目录
    python export.py --flat             # 不分层，全部平铺
"""
from portable_paths import MEMORY_HOME
import argparse
import json
import re
import shutil
import sqlite3
import sys
from pathlib import Path

DB = str(MEMORY_HOME / "selfmem.db")
OUT = str(MEMORY_HOME / "export")

# Windows 文件名非法字符
BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_name(s: str, fallback="untitled", maxlen=80) -> str:
    s = BAD.sub("_", str(s or "")).strip().strip(".")
    s = re.sub(r"\s+", " ", s)
    if not s:
        s = fallback
    if s.upper() in RESERVED:
        s = "_" + s
    return s[:maxlen]


def yaml_scalar(v):
    if v is None:
        return '""'
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{s}"'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DB)
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--flat", action="store_true", help="全部平铺，不按 kind/日期分层")
    ap.add_argument("--keep", action="store_true", help="保留已有目录（默认先清空）")
    args = ap.parse_args()

    db_path = Path(args.db)
    out = Path(args.out)
    if not db_path.exists():
        sys.exit(f"数据库不存在: {db_path}")

    if out.exists() and not args.keep:
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT * FROM docs ORDER BY kind, created_at, title"
    ).fetchall()

    stats = {"files": 0, "bytes": 0, "by_kind": {}}
    index = []

    for r in rows:
        kind = r["kind"] or "other"
        title = r["title"] or Path(r["id"]).stem
        name = safe_name(title) + ".md"

        if args.flat:
            d = out
        else:
            # 分层：kind / (entities 用 subtype 分类；其它用年月)
            if kind == "entities" and r["subtype"]:
                d = out / kind / safe_name(r["subtype"], "未分类")
            elif kind == "events" and r["created_at"]:
                d = out / kind / str(r["created_at"])[:7]
            else:
                d = out / kind
        d.mkdir(parents=True, exist_ok=True)

        # 同名去冲突
        target = d / name
        n = 1
        while target.exists():
            target = d / f"{safe_name(title)}-{n}.md"
            n += 1

        fm = [
            "---",
            f"id: {yaml_scalar(r['id'])}",
            f"kind: {yaml_scalar(kind)}",
        ]
        if r["subtype"]:
            fm.append(f"subtype: {yaml_scalar(r['subtype'])}")
        fm += [
            f"title: {yaml_scalar(title)}",
            f"created: {yaml_scalar(r['created_at'])}",
            f"chars: {int(r['n_chars'] or 0)}",
        ]
        for key in ('importance','tags','provenance','memory_layer','scope','scope_known','status','expires_at','source_ref','revision'):
            if key in r.keys():fm.append(f"{key}: {yaml_scalar(r[key])}")
        if r["has_privacy"]:
            fm.append("has_privacy: true")
        if r["fields_json"]:
            try:
                kw = sorted(json.loads(r["fields_json"]).keys())
                fm.append("fields: " + "[" + ", ".join(yaml_scalar(k) for k in kw) + "]")
            except Exception:
                pass
        fm.append(f"source_path: {yaml_scalar(r['source_path'])}")
        fm.append("---")

        parts = ["\n".join(fm), "", f"# {title}", ""]
        if r["summary"]:
            parts += ["> " + str(r["summary"]).replace("\n", " ").strip(), ""]
        parts += [r["body"] or "", ""]

        text = "\n".join(parts)
        target.write_text(text, encoding="utf-8")

        stats["files"] += 1
        stats["bytes"] += len(text.encode("utf-8"))
        stats["by_kind"][kind] = stats["by_kind"].get(kind, 0) + 1
        rel = target.relative_to(out).as_posix()
        index.append((kind, r["created_at"] or "", title, rel))

    # 生成总索引，方便人和工具直接浏览
    lines = ["# 记忆导出索引", "", f"共 {stats['files']} 条。SQLite 为运行真源，本目录为可读镜像；完整恢复使用 memory_archive.py。", ""]
    for kind in sorted({k for k, *_ in index}):
        lines += [f"## {kind}", ""]
        for k, created, title, rel in index:
            if k != kind:
                continue
            lines.append(f"- [{title}]({rel})  `{created}`")
        lines.append("")
    (out / "INDEX.md").write_text("\n".join(lines), encoding="utf-8")

    con.close()
    print("=" * 56)
    print(f"导出完成 -> {out}")
    print(f"  文档 {stats['files']} 个，正文 {stats['bytes']/1024:.1f} KB")
    print(f"  按类型: {stats['by_kind']}")
    print(f"  总索引: {out / 'INDEX.md'}")
    print("=" * 56)


if __name__ == "__main__":
    main()