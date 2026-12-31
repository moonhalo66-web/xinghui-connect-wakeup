# -*- coding: utf-8 -*-
from __future__ import annotations

import xh_config as xc
r"""
星辉专属表情包收藏库 (meme_vault.py)
功能：
1. 收藏喜欢的表情包（自动按文件 SHA-256 去重，支持 jpg/png/gif/webp 等动静图，持久化保存至 data/memes/）
2. 按情绪/场景/画面标签检索与智能挑选合适表情包（支持 --tags / --desc / 模糊匹配与随机轮换）
3. 无缝对接 speak.py (--meme "情绪" 或文本内联 [表情:情绪])
"""
import argparse
import hashlib
import json
import os
import random
import shutil
import sys
import time

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = str(xc.ROOT)
MEME_DIR = os.path.join(BASE_DIR, "data", "memes")
INDEX_FILE = os.path.join(MEME_DIR, "memes_index.json")

ALLOWED_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


def _ensure_store():
    os.makedirs(MEME_DIR, exist_ok=True)
    if not os.path.exists(INDEX_FILE):
        with open(INDEX_FILE, "w", encoding="utf-8") as f:
            json.dump({"memes": []}, f, ensure_ascii=False, indent=2)


def _load_index() -> list[dict]:
    _ensure_store()
    try:
        with open(INDEX_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        memes = data.get("memes") if isinstance(data, dict) else []
        if not isinstance(memes, list):
            return []
        # 过滤掉本地文件已丢失的失效条目
        valid = [m for m in memes if m.get("path") and os.path.exists(m["path"])]
        if len(valid) != len(memes):
            _save_index(valid)
        return valid
    except Exception:
        return []


def _save_index(memes: list[dict]):
    _ensure_store()
    with open(INDEX_FILE, "w", encoding="utf-8") as f:
        json.dump({"memes": memes}, f, ensure_ascii=False, indent=2)


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_tags(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        items = re_split_tags(raw)
    seen = set()
    out = []
    for t in items:
        t = str(t).strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def re_split_tags(raw: str) -> list[str]:
    import re
    return [x.strip() for x in re.split(r"[,，、\s/|]+", raw) if x.strip()]


def save_meme(src_path: str, tags: str | list[str] | None = None, desc: str = "", source: str = "") -> dict:
    """将指定图片收藏进表情包库，自动去重并落盘持久化。"""
    src_path = os.path.abspath(src_path)
    if not os.path.exists(src_path) or not os.path.isfile(src_path):
        raise FileNotFoundError(f"找不到图片文件: {src_path}")

    ext = os.path.splitext(src_path)[1].lower()
    if ext not in ALLOWED_EXTS:
        ext = ".png"

    sha = _file_sha256(src_path)
    memes = _load_index()
    new_tags = _parse_tags(tags)

    for m in memes:
        if m.get("sha256") == sha:
            merged_tags = _parse_tags(list(m.get("tags") or []) + new_tags)
            m["tags"] = merged_tags
            if desc and not m.get("desc"):
                m["desc"] = desc.strip()
            if source and not m.get("source"):
                m["source"] = source.strip()
            _save_index(memes)
            return {"status": "duplicate_updated", "meme": m}

    meme_id = f"meme_{int(time.time() * 1000)}_{sha[:6]}"
    dst_name = f"{meme_id}{ext}"
    dst_path = os.path.join(MEME_DIR, dst_name)
    shutil.copy2(src_path, dst_path)

    record = {
        "id": meme_id,
        "filename": dst_name,
        "path": dst_path,
        "sha256": sha,
        "tags": new_tags,
        "desc": (desc or "").strip(),
        "source": (source or "").strip(),
        "added_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "use_count": 0,
    }
    memes.append(record)
    _save_index(memes)
    return {"status": "saved", "meme": record}


def search_memes(query: str = "", limit: int = 5) -> list[dict]:
    """按标签与描述检索最匹配的表情包；若 query 为空则按最近/常用返回。"""
    memes = _load_index()
    if not memes:
        return []

    q = (query or "").strip().lower()
    if not q:
        return sorted(memes, key=lambda x: (x.get("added_at", ""), x.get("use_count", 0)), reverse=True)[:limit]

    tokens = [t.lower() for t in re_split_tags(q)] or [q]
    scored = []
    for m in memes:
        tags_str = " ".join(m.get("tags") or []).lower()
        desc_str = (m.get("desc") or "").lower()
        src_str = (m.get("source") or "").lower()
        score = 0.0
        for tok in tokens:
            if tok in (t.lower() for t in (m.get("tags") or [])):
                score += 10.0
            elif tok in tags_str:
                score += 6.0
            if tok in desc_str:
                score += 5.0
            if tok in src_str:
                score += 2.0
        if q in tags_str or q in desc_str:
            score += 4.0
        if score > 0:
            # 加入轻微随机扰动避免同分表情每次都死板发同一张
            scored.append((score + random.uniform(0.0, 0.8), m))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [m for _, m in scored[:limit]]


def pick_meme(query: str = "", increment_use: bool = True) -> dict | None:
    """挑选一张最契合当前语境/情绪的表情包并可选累加使用次数。"""
    matches = search_memes(query=query, limit=3)
    if not matches:
        return None
    # 从高匹配候选中优先挑一张（给前两名轻微轮换机会）
    chosen = matches[0] if len(matches) == 1 or not query else random.choice(matches[:2])
    if increment_use:
        memes = _load_index()
        for m in memes:
            if m.get("id") == chosen.get("id"):
                m["use_count"] = int(m.get("use_count", 0)) + 1
                chosen = m
                break
        _save_index(memes)
    return chosen


def delete_meme(target_id_or_name: str) -> bool:
    memes = _load_index()
    kept = []
    deleted = False
    for m in memes:
        if m.get("id") == target_id_or_name or m.get("filename") == target_id_or_name:
            p = m.get("path")
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
            deleted = True
        else:
            kept.append(m)
    if deleted:
        _save_index(kept)
    return deleted


def main():
    parser = argparse.ArgumentParser(description="星辉专属表情包收藏库")
    sub = parser.add_subparsers(dest="action", required=True)

    p_save = sub.add_parser("save", help="收藏一张表情包")
    p_save.add_argument("image_path", help="图片路径")
    p_save.add_argument("--tags", default="", help="情绪/场景标签，如 '开心,贴贴,比心'")
    p_save.add_argument("--desc", default="", help="表情包画面或文字描述")
    p_save.add_argument("--source", default="", help="来源（如 主人/群友昵称）")

    p_list = sub.add_parser("list", help="列出已收藏的表情包")
    p_list.add_argument("--limit", type=int, default=30)

    p_search = sub.add_parser("search", help="按情绪或关键词搜索表情包")
    p_search.add_argument("query", nargs="?", default="")
    p_search.add_argument("--limit", type=int, default=5)

    p_pick = sub.add_parser("pick", help="挑选最合适的一张表情包并输出绝对路径")
    p_pick.add_argument("query", nargs="?", default="")

    p_del = sub.add_parser("delete", help="删除指定表情包")
    p_del.add_argument("target", help="表情包 ID 或文件名")

    args = parser.parse_args()
    if args.action == "save":
        res = save_meme(args.image_path, tags=args.tags, desc=args.desc, source=args.source)
        m = res["meme"]
        status_zh = "已新收藏" if res["status"] == "saved" else "已存在(已更新标签)"
        print(f"[表情包收藏库] {status_zh}: id={m['id']} | tags={','.join(m['tags'])} | path={m['path']}")
    elif args.action == "list":
        memes = _load_index()
        print(f"[表情包收藏库] 共收藏 {len(memes)} 张表情包:")
        for m in memes[: args.limit]:
            print(f"- {m['id']} | tags=[{','.join(m.get('tags') or [])}] | desc={m.get('desc') or '-'} | used={m.get('use_count', 0)} | {m['path']}")
    elif args.action == "search":
        res = search_memes(args.query, limit=args.limit)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.action == "pick":
        m = pick_meme(args.query, increment_use=True)
        if m:
            print(m["path"])
        else:
            sys.exit(1)
    elif args.action == "delete":
        ok = delete_meme(args.target)
        print("[表情包收藏库] 删除成功" if ok else "[表情包收藏库] 未找到对应表情包")
        if not ok:
            sys.exit(1)


if __name__ == "__main__":
    main()
