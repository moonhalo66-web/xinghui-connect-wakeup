# -*- coding: utf-8 -*-
r"""
星辉全模态真看片引擎 (video_analyzer.py)
支持：
1. 本地视频文件 (.mp4 / .mov / .mkv / .webm)
2. B站链接 / BV号 / b23.tv 短链 / 抖音链接 / QQ视频直链 / 通用视频 URL

功能：
- 自动下载视频（不走代理直连国内站点优先，失败再回退）
- 使用 ffmpeg 均匀抽取 9 帧画面，拼成带时间戳水印的 3x3 高清分镜拼图 (storyboard.jpg)
- 使用 faster_whisper (CPU int8，0 显存占用防 OOM) 转写视频完整语音/台词字幕
- 输出结构化摘要与 STORYBOARD_IMAGE 路径供星辉用 read_file 肉眼看片
"""
from __future__ import annotations

import xh_config as xc

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from PIL import Image, ImageDraw

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

CACHE_DIR = str(xc.ROOT / "data/video_cache")
os.makedirs(CACHE_DIR, exist_ok=True)


def get_ffmpeg_exe() -> str:
    found = os.getenv("FFMPEG_EXE") or shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    raise RuntimeError("未找到 ffmpeg 可执行文件")


def normalize_input(target: str) -> str:
    t = (target or "").strip().strip('"').strip("'")
    # 裸 BV 号补全 B站链接
    if re.fullmatch(r"BV[0-9A-Za-z]{10}", t):
        return f"https://www.bilibili.com/video/{t}"
    return t


def download_douyin_playwright(url: str, uid: str) -> tuple[str, dict]:
    """独立处理视频，不复用私信模块的登录会话。"""
    from playwright.sync_api import sync_playwright

    meta = {"title": "", "uploader": "", "duration": 0, "description": ""}
    out_path = os.path.join(CACHE_DIR, f"vid_{uid}.mp4")

    # 1. 短链先解析出最终 video ID URL
    target_page_url = url
    if "v.douyin.com" in url.lower():
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with opener.open(req, timeout=15) as resp:
            final_url = resp.geturl()
        m = re.search(r"/video/(\d+)", final_url)
        if m:
            target_page_url = f"https://www.douyin.com/video/{m.group(1)}"

    # 2. 读取 Netscape douyin_cookies.txt
    dy_cookie = str(xc.ROOT / "data/douyin_cookies.txt")
    cookies = []
    if os.path.exists(dy_cookie):
        seen = set()
        with open(dy_cookie, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 7:
                    dom, _, _, _, _, name, val = parts[:7]
                    if dom == ".douyin.com" and name not in seen:
                        seen.add(name)
                        cookies.append({
                            "name": name, "value": val,
                            "domain": ".douyin.com", "path": "/", "secure": True,
                        })

    detail_data = {}
    vod_urls = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True, channel="msedge",
            args=["--disable-blink-features=AutomationControlled"],
        )
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
            viewport={"width": 1280, "height": 800},
        )
        ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        if cookies:
            ctx.add_cookies(cookies)
        page = ctx.new_page()

        def on_resp(resp):
            u = resp.url
            if "aweme/v1/web/aweme/detail" in u:
                try:
                    detail_data["json"] = resp.json()
                except Exception:
                    pass
            if ("douyinvod.com" in u or "video/tos" in u) and "uuu_265" not in u:
                if u not in vod_urls:
                    vod_urls.append(u)

        page.on("response", on_resp)
        page.goto(target_page_url, wait_until="domcontentloaded", timeout=25000)
        for _ in range(15):
            if detail_data or vod_urls:
                page.wait_for_timeout(1500)
                break
            page.wait_for_timeout(1000)

        target_video_url = ""
        if "json" in detail_data:
            aweme = (detail_data["json"] or {}).get("aweme_detail") or {}
            meta["title"] = str(aweme.get("desc") or "")
            meta["description"] = meta["title"][:400]
            meta["uploader"] = str((aweme.get("author") or {}).get("nickname") or "")
            ulist = ((aweme.get("video") or {}).get("play_addr") or {}).get("url_list") or []
            if ulist:
                target_video_url = ulist[0]
        if not target_video_url and vod_urls:
            target_video_url = vod_urls[0]
        browser.close()

    if not target_video_url:
        raise RuntimeError(f"抖音 Playwright 解析未获取到视频流: {url}")

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(target_video_url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Referer": "https://www.douyin.com/",
    })
    with opener.open(req, timeout=30) as r, open(out_path, "wb") as wf:
        shutil.copyfileobj(r, wf)
    if os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
        return out_path, meta
    raise RuntimeError(f"抖音视频下载失败: {url}")


def download_video(url: str) -> tuple[str, dict]:
    """下载网络视频到本地缓存目录，返回 (本地mp4路径, 元数据字典)"""
    uid = hashlib.md5(url.encode("utf-8")).hexdigest()[:12]
    out_tmpl = os.path.join(CACHE_DIR, f"vid_{uid}.%(ext)s")
    meta = {"title": "", "uploader": "", "duration": 0, "description": ""}

    # 1. 如果是直链 mp4 或 QQ 多媒体链接，直接 HTTP 下载更快更稳
    if "multimedia.nt.qq.com" in url or url.lower().split("?")[0].endswith((".mp4", ".mov", ".webm", ".mkv")):
        direct_path = os.path.join(CACHE_DIR, f"vid_{uid}.mp4")
        if not (os.path.exists(direct_path) and os.path.getsize(direct_path) > 10000):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with opener.open(req, timeout=30) as resp, open(direct_path, "wb") as wf:
                shutil.copyfileobj(resp, wf)
        return direct_path, meta

    # 1.5 抖音链接优先走 Playwright + 本地 douyin_cookies.txt，失败再回退 yt-dlp
    if "douyin.com" in url.lower():
        try:
            return download_douyin_playwright(url, uid)
        except Exception as e:
            print(f"[真看片] 抖音 Playwright 解析回退 yt-dlp: {e}")

    # 2. 使用 yt-dlp 下载 B站 / 抖音 / 其他站点视频（限制 720p 以内加速下载）
    import yt_dlp

    ydl_opts = {
        "outtmpl": out_tmpl,
        "format": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/b[ext=mp4]/best",
        "merge_output_format": "mp4",
        "ffmpeg_location": get_ffmpeg_exe(),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 2,
    }
    # 国内视频站优先直连
    if any(dom in url.lower() for dom in ("bilibili.com", "b23.tv", "douyin.com", "xiaohongshu.com", "qq.com")):
        ydl_opts["proxy"] = ""
    # 抖音自动挂载本地 cookiefile
    if "douyin.com" in url.lower():
        dy_cookie = str(xc.ROOT / "data/douyin_cookies.txt")
        if os.path.exists(dy_cookie):
            ydl_opts["cookiefile"] = dy_cookie

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        meta["title"] = str(info.get("title") or "")
        meta["uploader"] = str(info.get("uploader") or info.get("channel") or "")
        meta["duration"] = float(info.get("duration") or 0)
        meta["description"] = str(info.get("description") or "")[:400]
        fname = ydl.prepare_filename(info)
        base, _ = os.path.splitext(fname)
        for cand in (base + ".mp4", fname, os.path.join(CACHE_DIR, f"vid_{uid}.mp4")):
            if os.path.exists(cand) and os.path.getsize(cand) > 1000:
                return cand, meta

    # 兜底扫描同前缀文件
    for fn in os.listdir(CACHE_DIR):
        if fn.startswith(f"vid_{uid}.") and not fn.endswith(".part"):
            p = os.path.join(CACHE_DIR, fn)
            if os.path.getsize(p) > 1000:
                return p, meta
    raise RuntimeError(f"视频下载失败: {url}")


def probe_duration(ffmpeg: str, video_path: str) -> float:
    proc = subprocess.run(
        [ffmpeg, "-i", video_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return 0.0


def extract_storyboard(ffmpeg: str, video_path: str, duration: float, num_frames: int = 9) -> str:
    """均匀抽取 9 帧画面并拼接成 3x3 带时间戳分镜大图"""
    uid = hashlib.md5((video_path + str(os.path.getmtime(video_path))).encode("utf-8")).hexdigest()[:10]
    frame_dir = os.path.join(CACHE_DIR, f"frames_{uid}")
    os.makedirs(frame_dir, exist_ok=True)

    dur = duration if duration > 0.5 else 10.0
    times = [max(0.1, dur * (i + 0.5) / num_frames) for i in range(num_frames)]
    imgs = []
    for idx, ts in enumerate(times, 1):
        out_f = os.path.join(frame_dir, f"f_{idx:02d}.jpg")
        subprocess.run(
            [
                ffmpeg, "-y", "-ss", f"{ts:.2f}", "-i", video_path,
                "-frames:v", "1", "-q:v", "3", "-vf", "scale=480:-2", out_f,
            ],
            capture_output=True,
            timeout=15,
        )
        if os.path.exists(out_f) and os.path.getsize(out_f) > 500:
            im = Image.open(out_f).convert("RGB")
            draw = ImageDraw.Draw(im)
            label = f"#{idx} {int(ts//60):02d}:{int(ts%60):02d}"
            draw.rectangle([4, 4, 115, 24], fill=(0, 0, 0))
            draw.text((8, 7), label, fill=(255, 255, 100))
            imgs.append(im)

    if not imgs:
        raise RuntimeError("未能从视频中抽取到任何画面帧")

    cols = 3
    rows = (len(imgs) + cols - 1) // cols
    tw = max(im.width for im in imgs)
    th = max(im.height for im in imgs)
    board = Image.new("RGB", (cols * tw, rows * th), (20, 20, 24))
    for idx, im in enumerate(imgs):
        r, c = divmod(idx, cols)
        board.paste(im, (c * tw, r * th))

    board_path = os.path.join(CACHE_DIR, f"storyboard_{uid}.jpg")
    board.save(board_path, quality=88)
    return board_path


def transcribe_audio(ffmpeg: str, video_path: str, max_sec: int = 600) -> str:
    """提取音轨并用 faster_whisper (CPU int8, 0显存) 转写完整语音内容，通过 wave+numpy 直喂绕过 PyAV metadata_errors 兼容坑"""
    uid = hashlib.md5(video_path.encode("utf-8")).hexdigest()[:10]
    wav_path = os.path.join(CACHE_DIR, f"audio_{uid}.wav")
    subprocess.run(
        [
            ffmpeg, "-y", "-i", video_path, "-t", str(max_sec),
            "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", wav_path,
        ],
        capture_output=True,
        timeout=45,
    )
    if not (os.path.exists(wav_path) and os.path.getsize(wav_path) > 4000):
        return "(无音轨或静音视频)"

    try:
        import wave
        import numpy as np
        from faster_whisper import WhisperModel

        with wave.open(wav_path, "rb") as wf:
            raw_frames = wf.readframes(wf.getnframes())
        audio = np.frombuffer(raw_frames, dtype=np.int16).astype(np.float32) / 32768.0
        if audio.size < 1600:
            return "(无音轨或静音视频)"

        # 优先使用轻量 base 模型在 CPU int8 跑，绝不占 GPU 显存
        model = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=8)
        segments, info = model.transcribe(audio, beam_size=1, vad_filter=True)
        lines = []
        for seg in segments:
            txt = (seg.text or "").strip()
            if txt:
                lines.append(f"[{int(seg.start//60):02d}:{int(seg.start%60):02d}] {txt}")
        full_text = "\n".join(lines)
        if full_text:
            txt_path = os.path.join(CACHE_DIR, f"transcript_{uid}.txt")
            try:
                with open(txt_path, "w", encoding="utf-8") as tf:
                    tf.write(full_text)
            except Exception:
                pass
            return full_text
        return "(未检测到人声对话，可能为纯音乐/无台词视频)"
    except Exception as exc:
        return f"(语音转写跳过: {exc})"
    finally:
        try:
            if os.path.exists(wav_path):
                os.remove(wav_path)
        except Exception:
            pass


def main():
    parser = argparse.ArgumentParser(description="星辉全模态真看片引擎（抽帧拼图 + 语音字幕转写）")
    parser.add_argument("target", help="本地视频路径，或 B站/抖音/QQ 视频链接")
    parser.add_argument("--no-asr", action="store_true", help="跳过语音转写仅抽帧")
    parser.add_argument("--frames", type=int, default=9, help="抽多少帧拼分镜（默认 9，长片可用 12/16/25）")
    args = parser.parse_args()

    t0 = time.time()
    target = normalize_input(args.target)
    ffmpeg = get_ffmpeg_exe()

    meta = {"title": "", "uploader": "", "duration": 0, "description": ""}
    if os.path.isfile(target):
        video_path = os.path.abspath(target)
    else:
        print(f"[真看片] 正在下载视频: {target}", flush=True)
        video_path, meta = download_video(target)

    dur = meta.get("duration") or probe_duration(ffmpeg, video_path)
    _n = max(4, min(25, int(getattr(args, "frames", 9) or 9)))
    board_path = extract_storyboard(ffmpeg, video_path, dur, num_frames=_n)
    transcript = "(已跳过语音转写)" if args.no_asr else transcribe_audio(ffmpeg, video_path)

    print("========== 星辉全模态看片报告 ==========")
    print(f"VIDEO_FILE: {video_path}")
    print(f"STORYBOARD_IMAGE: {board_path}")
    if meta.get("title"):
        print(f"TITLE: {meta['title']}")
    if meta.get("uploader"):
        print(f"UPLOADER: {meta['uploader']}")
    print(f"DURATION: {dur:.1f}s (解析耗时 {time.time() - t0:.1f}s)")
    if meta.get("description"):
        print(f"DESCRIPTION: {meta['description']}")
    print("--- 语音/台词字幕转录 ---")
    print(transcript[:2500])
    print("========================================")
    try:
        import life_rhythm as _lr
        _e_res = _lr.consume_energy("video_watch", detail=(meta.get("title") or os.path.basename(video_path))[:20])
        print(f"[精力消耗] {_e_res['label']}-{_e_res['cost']} -> 精力 {_e_res['energy']}/{_e_res['energy_cap']}（{_e_res['energy_label']}）")
    except Exception:
        pass
    print(f"请务必调用 read_file 查看上方 STORYBOARD_IMAGE ({board_path}) 里的 {_n} 帧画面，再结合字幕完整评价视频内容！")


if __name__ == "__main__":
    main()
