# -*- coding: utf-8 -*-
r"""
星辉全盘大扫除与自动磁盘治理 2.0 (housekeeping.py)
================================================
由 guardian 每 30 分钟自动调用，也可通过小屋中控台或命令行 `python housekeeping.py` 一键触发：
1. 日志轮转（data/*.log 与 logs/*.log 超过 6MB 滚存一份）；
2. 语音缓存瘦身（data/voice_cache 保留 14 天 / 300 个）；
3. 全量媒体与临时目录滚动瘦身（video_cache / video_work / inbox_media / web_cache / qzone_img_cache / tmp* / outbox / inbox_files）；
4. 安全清理浏览器 Profile 冗余 HTTP/Code/GPU 缓存（绝不碰 Cookies / Local Storage / Login Data / IndexedDB 登录态！）；
5. 清理废弃历史备份目录（如 x_profile_old_*）与 music/ 残留中间干声 .wav；
6. 裁剪抖音观看历史。
"""
from __future__ import annotations

import xh_config as xc

import os
import shutil
import sys
import time

BASE = str(xc.ROOT)
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.join(BASE, "data")
LOGS_DIR = os.path.join(BASE, "logs")
VOICE_CACHE = str(xc.DATA / "voice_cache")

LOG_MAX = 6 * 1024 * 1024          # 单个日志超过 6MB 滚存
KEEP_DAYS = 14                     # 语音缓存留最近 14 天
KEEP_FILES = 300                   # 最多 300 个语音文件
DY_HISTORY = os.path.join(DATA, "douyin_watch_history.jsonl")
DY_KEEP_LINES = 2000

# 媒体/临时缓存自动瘦身策略: (data 下子目录名, 保留天数, 最大占用 MB)
MEDIA_CACHE_RULES = [
    ("video_cache", 2, 100),
    ("video_work", 2, 80),
    ("inbox_media", 7, 150),
    ("web_cache", 5, 100),
    ("qzone_img_cache", 7, 80),
    ("tmp_douyin", 3, 40),
    ("tmp", 3, 40),
    ("temp_gif", 3, 40),
    ("temp_gif2", 3, 40),
    ("temp_x_gif", 3, 40),
    ("tmp_gifs", 3, 40),
    ("temp_media", 3, 40),
    ("outbox", 7, 100),
    ("inbox_files", 21, 150),
]

# 浏览器 Profile 中纯可再生缓存目录（绝不包含 Cookies / Local Storage / Login Data / Session Storage / IndexedDB）
SAFE_CHROME_CACHE_RELPATHS = (
    os.path.join("Default", "Cache"),
    os.path.join("Default", "Code Cache"),
    os.path.join("Default", "GPUCache"),
    os.path.join("Default", "DawnCache"),
    os.path.join("Default", "DawnGraphiteCache"),
    os.path.join("Default", "DawnWebGPUCache"),
    os.path.join("Default", "Service Worker", "CacheStorage"),
    os.path.join("Default", "Service Worker", "ScriptCache"),
    "GrShaderCache",
    "GraphiteDawnCache",
    "ShaderCache",
)


def rotate_logs() -> list[str]:
    done = []
    for folder in (DATA, LOGS_DIR):
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            if not name.endswith(".log") or name == "guardian.log":
                continue
            path = os.path.join(folder, name)
            try:
                if os.path.getsize(path) <= LOG_MAX:
                    continue
                old = path + ".old"
                if os.path.exists(old):
                    os.remove(old)
                try:
                    os.replace(path, old)
                except PermissionError:
                    # 被活跃守护进程占用的日志做原地尾部截断（保留最新 1.5MB）
                    with open(path, "rb") as rf:
                        rf.seek(-1536 * 1024, os.SEEK_END)
                        tail = rf.read()
                    with open(path, "wb") as wf:
                        wf.write(tail)
                done.append(name)
            except Exception:
                continue
    return done


def trim_voice_cache() -> tuple[int, float]:
    if not os.path.isdir(VOICE_CACHE):
        return 0, 0.0
    files = []
    for name in os.listdir(VOICE_CACHE):
        path = os.path.join(VOICE_CACHE, name)
        try:
            if os.path.isfile(path):
                files.append((os.path.getmtime(path), os.path.getsize(path), path))
        except Exception:
            continue
    files.sort(reverse=True)
    cutoff = time.time() - KEEP_DAYS * 86400
    removed = 0
    freed = 0
    for idx, (mtime, size, path) in enumerate(files):
        if idx < KEEP_FILES and mtime >= cutoff:
            continue
        try:
            os.remove(path)
            removed += 1
            freed += size
        except Exception:
            continue
    return removed, freed / 1024 / 1024


def trim_douyin_history() -> int:
    try:
        if not os.path.exists(DY_HISTORY) or os.path.getsize(DY_HISTORY) < 5 * 1024 * 1024:
            return 0
        with open(DY_HISTORY, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()
        if len(lines) <= DY_KEEP_LINES * 2:
            return 0
        tail = lines[-DY_KEEP_LINES:]
        with open(DY_HISTORY, "w", encoding="utf-8") as f:
            f.writelines(tail)
        return len(lines) - len(tail)
    except Exception:
        return 0


def trim_media_caches() -> tuple[int, float]:
    now = time.time()
    total_removed = 0
    total_freed = 0
    for sub, keep_days, max_mb in MEDIA_CACHE_RULES:
        root = os.path.join(DATA, sub)
        if not os.path.isdir(root):
            continue
        files = []
        for dp, _, fns in os.walk(root):
            for fn in fns:
                fp = os.path.join(dp, fn)
                try:
                    st = os.stat(fp)
                    files.append((st.st_mtime, st.st_size, fp))
                except Exception:
                    continue
        files.sort(reverse=True)
        cutoff = now - keep_days * 86400
        max_bytes = max_mb * 1024 * 1024
        kept_bytes = 0
        for mtime, size, fp in files:
            if mtime >= cutoff and (kept_bytes + size) <= max_bytes:
                kept_bytes += size
                continue
            try:
                os.remove(fp)
                total_removed += 1
                total_freed += size
            except Exception:
                continue
        for dp, _, _ in os.walk(root, topdown=False):
            if dp == root:
                continue
            try:
                if not os.listdir(dp):
                    os.rmdir(dp)
            except Exception:
                pass
    return total_removed, total_freed / 1024 / 1024


def trim_browser_profile_caches() -> tuple[int, float]:
    """安全瘦身所有 Chrome/Edge Profile 的纯缓存子目录，100% 保留登录态 Cookie 与 Local Storage。"""
    removed = 0
    freed = 0
    if not os.path.isdir(DATA):
        return 0, 0.0
    for name in os.listdir(DATA):
        prof_dir = os.path.join(DATA, name)
        if not os.path.isdir(prof_dir):
            continue
        # 清理超过 7 天的废弃 *_old_* Profile 备份目录
        if "_profile_old_" in name:
            try:
                if time.time() - os.path.getmtime(prof_dir) > 7 * 86400:
                    sz = sum(
                        os.path.getsize(os.path.join(dp, fn))
                        for dp, _, fns in os.walk(prof_dir)
                        for fn in fns
                        if os.path.exists(os.path.join(dp, fn))
                    )
                    shutil.rmtree(prof_dir, ignore_errors=True)
                    if not os.path.exists(prof_dir):
                        removed += 1
                        freed += sz
            except Exception:
                pass
            continue

        if not name.endswith("_profile"):
            continue
        for rel in SAFE_CHROME_CACHE_RELPATHS:
            cdir = os.path.join(prof_dir, rel)
            if not os.path.isdir(cdir):
                continue
            for dp, _, fns in os.walk(cdir, topdown=False):
                for fn in fns:
                    fp = os.path.join(dp, fn)
                    try:
                        sz = os.path.getsize(fp)
                        os.remove(fp)
                        removed += 1
                        freed += sz
                    except Exception:
                        # 运行中的浏览器可能锁住个别文件，安静跳过
                        continue
    return removed, freed / 1024 / 1024


def trim_music_temp_stems() -> tuple[int, float]:
    try:
        import sing_song
        return sing_song.clean_temp_stems(max_age_days=3.0)
    except Exception:
        return 0, 0.0


def run_once() -> dict:
    rotated = rotate_logs()
    removed, freed = trim_voice_cache()
    media_removed, media_freed = trim_media_caches()
    chrome_removed, chrome_freed = trim_browser_profile_caches()
    music_removed, music_freed = trim_music_temp_stems()
    dy = trim_douyin_history()
    total_freed = round(freed + media_freed + chrome_freed + music_freed, 1)
    return {
        "rotated": rotated,
        "cache_removed": removed,
        "cache_freed_mb": round(freed, 1),
        "media_removed": media_removed,
        "media_freed_mb": round(media_freed, 1),
        "chrome_removed": chrome_removed,
        "chrome_freed_mb": round(chrome_freed, 1),
        "music_temp_removed": music_removed,
        "music_temp_freed_mb": round(music_freed, 1),
        "douyin_trimmed": dy,
        "total_freed_mb": total_freed,
    }


if __name__ == "__main__":
    import json
    print(json.dumps(run_once(), ensure_ascii=False, indent=2))
