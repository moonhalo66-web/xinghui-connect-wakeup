# -*- coding: utf-8 -*-
r"""
星辉唱歌快捷调用入口 (sing_song.py - 女声音源优先 + 质量门控版)
遵循主人 Owner 最新指示：
1. 音源优先选用【女生版本】（搜索与本地匹配均优先女声版/女歌手/女声翻唱，自动检测并排除低沉男声音源）
2. 如果剥离/脱离人声或转换效果不好，自动回退使用高音质女声原音源
"""

import xh_config as xc
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request

BASE_DIR = str(xc.ROOT)
MUSIC_DIR = os.path.join(BASE_DIR, "music")
RUNTIME_PYTHON = os.environ.get("VOICE_PYTHON") or sys.executable
FFMPEG = (os.getenv("FFMPEG_EXE") or "ffmpeg")
SING_PY = os.path.join(MUSIC_DIR, "sing.py")

FEMALE_HINTS = (
    "女声", "女版", "女生", "买辣椒也用券", "冯沁苑", "封茗囧菌", "洛天依", "祈Inory", "鹿乃",
    "花泽香菜", "双笙", "陈雪凝", "郁可唯", "田馥甄", "王欣宇", "房东的猫", "阿YueYue",
    "不是花火呀", "小阿七", "等什么君", "银临", "Akie秋绘", "hanser", "黄霄雲", "周深",
    "邓紫棋", "张韶涵", "王菲", "蔡依林", "孙燕姿", "梁静茹", "陈粒", "程响", "韩安旭"
)
MALE_HINTS = ("男声", "男版", "DJ", "烟嗓男", "黑嗓")


BAD_HINTS = ("remix", "dj", "电音", "慢摇", "串烧", "鬼畜", "伴奏", "instrumental", "纯音乐", "夜店", "嗨曲")
SOFT_PENALTY_HINTS = ("3d环绕", "3d", "8d", "立体声", "环绕", "变速", "加快", "加速", "降调", "升调", "nightcore", "live", "现场", "钢琴版", "吉他版")
MODIFIER_WORDS = {"女声", "女版", "女生", "男声", "男版", "翻唱", "cover", "完整版", "原版", "高清", "无损", "歌词", "mv"}


def _safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_") or "song"


def _extract_core_tokens(keyword: str) -> list[str]:
    """把用户输入拆成用于严格校验的核心词元（英文单词 + 中文词段），过滤修饰词。"""
    cleaned = re.sub(r"[《》「」『』【】()（）\[\]\-—–_/,，、·.!?！？:：]+", " ", keyword.lower())
    raw_tokens = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", cleaned)
    tokens = [t for t in raw_tokens if t and t not in MODIFIER_WORDS]
    return tokens or raw_tokens


def _matches_query(keyword: str, title: str, author: str = "") -> bool:
    """校验候选歌曲的歌名+歌手/标题是否真实匹配用户关键词，防止抓错歌。"""
    tokens = _extract_core_tokens(keyword)
    if not tokens:
        return True
    haystack = f"{title} {author}".lower()
    haystack_compact = re.sub(r"\s+", "", haystack)

    matched = 0
    for tok in tokens:
        if re.fullmatch(r"[a-z0-9]+", tok):
            # 英文/数字词元：单词边界或紧凑包含（兼容连写）
            if re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", haystack) or (len(tok) >= 4 and tok in haystack_compact):
                matched += 1
        else:
            # 中文词段：整段命中，或 2 字以上时至少 80% 单字命中
            if tok in haystack_compact:
                matched += 1
            elif len(tok) >= 2:
                char_hits = sum(1 for ch in tok if ch in haystack_compact)
                if char_hits / len(tok) >= 0.8:
                    matched += 1

    # 词元 <= 2 个要求全部命中；词元较多时要求至少命中 80%（且至少 2 个）
    if len(tokens) <= 2:
        return matched == len(tokens)
    return matched >= max(2, int(len(tokens) * 0.8 + 0.999))


def _is_bad_title(keyword: str, title: str, author: str = "") -> bool:
    """过滤 DJ/remix/伴奏/鬼畜等，但若用户自己点名要的词则放行。"""
    kw_low = keyword.lower()
    full_low = f"{title} {author}".lower()
    for b in BAD_HINTS:
        if b in full_low and b not in kw_low:
            return True
    return False


def _has_explicit_artist(keyword: str) -> bool:
    """粗略判断用户是否同时报了作者和歌名（多词段或带分隔符）。"""
    if re.search(r"[-—–/|·]", keyword):
        return True
    tokens = _extract_core_tokens(keyword)
    return len(tokens) >= 2 and any(re.search(r"\s", keyword.strip()) for _ in [0])


def _check_is_female_audio(audio_path: str) -> bool:
    """快速抽样检测音频中位基频是否属于女声区间 (>= 185Hz)。"""
    try:
        cmd = [
            RUNTIME_PYTHON, "-c",
            (
                "import soundfile as sf, numpy as np, librosa, subprocess; "
                f"p = r'{audio_path}'; "
                f"ff = r'{FFMPEG}'; "
                "w = p + '_chk.wav'; "
                "subprocess.run([ff, '-y', '-ss', '25', '-t', '18', '-i', p, '-ar', '16000', '-ac', '1', w], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
                "y, sr = sf.read(w); "
                "import os; os.remove(w); "
                "act = y[np.abs(y) > 0.015]; "
                "f0 = librosa.yin(act, fmin=85, fmax=520, sr=sr) if len(act) > sr else np.array([250.0]); "
                "v = f0[(f0 > 90) & (f0 < 500)]; "
                "med = float(np.median(v)) if len(v) > 5 else 250.0; "
                "print(f'MED_F0={med:.1f}')"
            )
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        m = re.search(r"MED_F0=([\d.]+)", r.stdout)
        if m:
            med = float(m.group(1))
            print(f"[音源女声检测] {os.path.basename(audio_path)} 采样基频={med:.1f}Hz -> {'女声通过' if med >= 185.0 else '疑似男声'}")
            return med >= 185.0
    except Exception as e:
        print(f"[音源女声检测跳过] {e}")
    return True


def _find_local_song(target: str) -> str | None:
    if os.path.exists(target):
        return target
    safe = _safe_filename(target)
    candidates = [
        os.path.join(MUSIC_DIR, f"{safe}_female_raw.mp3"),
        os.path.join(MUSIC_DIR, f"{safe}_female_raw.m4a"),
        os.path.join(MUSIC_DIR, f"{target}.m4a"),
        os.path.join(MUSIC_DIR, f"{target}.mp3"),
        os.path.join(MUSIC_DIR, f"{target}.wav"),
        os.path.join(MUSIC_DIR, f"{target}.webm"),
        os.path.join(MUSIC_DIR, f"{target}_raw.m4a"),
        os.path.join(MUSIC_DIR, f"{target}_raw.mp3"),
        os.path.join(MUSIC_DIR, f"{safe}_raw.mp3"),
        os.path.join(MUSIC_DIR, f"{safe}_raw.m4a"),
        os.path.join(MUSIC_DIR, f"{safe}_raw.webm"),
    ]
    for c in candidates:
        if os.path.exists(c) and os.path.getsize(c) > 50000:
            if _has_explicit_artist(target) or _check_is_female_audio(c):
                return c
            else:
                print(f"[sing_song] 本地缓存 {os.path.basename(c)} 为男声版本，按主人指示优先重新搜寻女生版本...")
    return None


def _probe_ytdlp_meta(yt_dlp_exe: str, url: str) -> list[dict]:
    """用 yt-dlp --dump-json 获取视频元数据，不下载文件。"""
    try:
        r = subprocess.run(
            [yt_dlp_exe, "--dump-json", "--no-playlist", "--flat-playlist", url],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
        )
        items = []
        for line in (r.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                items.append(json.loads(line))
            except Exception:
                pass
        return items
    except Exception:
        return []


def _search_bilibili_candidates(keyword: str, prefer_female: bool) -> list[tuple[str, str, str]]:
    """检索 B 站候选视频，返回 [(url, title, author), ...]，优先 B 站搜索 API，失败回退 Bing。"""
    q_str = f"{keyword} 女声" if (prefer_female and "女" not in keyword) else keyword
    results: list[tuple[str, str, str]] = []
    seen_bvs: set[str] = set()

    # A. 尝试 B 站搜索接口
    try:
        api_url = (
            "https://api.bilibili.com/x/web-interface/search/type"
            f"?search_type=video&keyword={urllib.parse.quote(q_str)}&page=1&page_size=10"
        )
        req = urllib.request.Request(
            api_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Referer": "https://search.bilibili.com/",
                "Cookie": "buvid3=infoc;",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        for item in (data.get("data", {}).get("result") or []):
            bvid = item.get("bvid")
            if not bvid or bvid in seen_bvs:
                continue
            seen_bvs.add(bvid)
            title = re.sub(r"<[^>]+>", "", str(item.get("title", "")))
            author = str(item.get("author", ""))
            results.append((f"https://www.bilibili.com/video/{bvid}", title, author))
    except Exception as e:
        print(f"[sing_song] B站直搜接口跳过: {e}")

    # B. 若 B 站直搜无结果，回退 Bing site:bilibili.com/video，只收集 BV 号（标题稍后用 yt-dlp 实测核验）
    if not results:
        try:
            q = urllib.parse.quote(f"site:bilibili.com/video {q_str}")
            breq = urllib.request.Request(
                f"https://cn.bing.com/search?q={q}",
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            )
            bhtml = urllib.request.urlopen(breq, timeout=10).read().decode("utf-8", errors="ignore")
            for bvid in re.findall(r"BV[0-9A-Za-z]{10}", bhtml):
                if bvid not in seen_bvs:
                    seen_bvs.add(bvid)
                    results.append((f"https://www.bilibili.com/video/{bvid}", "", ""))
                if len(results) >= 6:
                    break
        except Exception as e:
            print(f"[sing_song] Bing 搜 B 站异常: {e}")

    return results


NETEASE_COOKIE_PATH = str(xc.ROOT / "data/netease_cookies.json")
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _load_netease_cookie() -> str:
    """加载本地网易云 SVIP 登录态 Cookie（不存在或损坏时静默返回空串）。"""
    if not os.path.exists(NETEASE_COOKIE_PATH):
        return ""
    try:
        with open(NETEASE_COOKIE_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        parts = [f"{c['name']}={c['value']}" for c in (d.get("cookies") or []) if c.get("name") and c.get("value")]
        if not parts and d.get("music_u"):
            parts = [f"MUSIC_U={d['music_u']}"]
        if not parts:
            return ""
        cstr = "; ".join(parts)
        if "os=" not in cstr:
            cstr += "; os=pc; appver=2.9.7"
        return cstr
    except Exception:
        return ""


def _get_netease_vip_url(sid: int | str, cookie_str: str) -> tuple[str, str]:
    """用登录态 SVIP Cookie 获取完整高音质 (320k exhigh) 播放直链，自动过滤 30s 试听版。"""
    if not cookie_str:
        return "", ""
    try:
        post_data = urllib.parse.urlencode({
            "ids": json.dumps([int(sid)]),
            "level": "exhigh",
            "encodeType": "mp3",
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://interface3.music.163.com/api/song/enhance/player/url/v1",
            data=post_data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
                "Referer": "https://music.163.com/",
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": cookie_str,
            },
        )
        with _DIRECT_OPENER.open(req, timeout=12) as resp:
            res = json.loads(resp.read().decode("utf-8", errors="replace"))
        item = (res.get("data") or [{}])[0]
        url = str(item.get("url") or "").strip()
        trial = item.get("freeTrialInfo")
        dur_ms = int(item.get("time") or 0)
        if url and not trial and (dur_ms == 0 or dur_ms >= 45000):
            br = int(item.get("br") or 0) // 1000
            lvl = item.get("level") or "vip"
            return url, f"SVIP/{lvl}/{br}k"
    except Exception as e:
        print(f"[sing_song] 网易云 SVIP 接口异常(ID:{sid}): {e}")
    return "", ""


def _auto_fetch_song(keyword: str) -> str | None:
    """全网搜寻音源：严格校验歌名与作者匹配，绝不乱顺延凑数；纯歌名时优先女声版。"""
    os.makedirs(MUSIC_DIR, exist_ok=True)
    safe = _safe_filename(keyword)
    out_mp3 = os.path.join(MUSIC_DIR, f"{safe}_female_raw.mp3")
    explicit_artist = _has_explicit_artist(keyword)

    # 1. 优先尝试网易云直链（已登录 SVIP 时自动走 320k 完整高音质直链）
    netease_cookie = _load_netease_cookie()
    if explicit_artist or ("女" in keyword):
        search_queries = [keyword]
    else:
        search_queries = [f"{keyword} 女声", keyword]

    fallback_male_content = None
    fallback_male_desc = ""
    vip_blocked_hits: list[str] = []

    for q_kw in search_queries:
        try:
            search_url = (
                "http://music.163.com/api/search/get/web?csrf_token=&hlpretag=&hlposttag="
                f"&s={urllib.parse.quote(q_kw)}&type=1&offset=0&total=true&limit=10"
            )
            req = urllib.request.Request(
                search_url,
                headers={"User-Agent": "Mozilla/5.0", "Referer": "http://music.163.com/"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            songs = data.get("result", {}).get("songs", []) or []

            matched_songs = []
            for s in songs:
                sname = str(s.get("name", ""))
                artists = "/".join(str(a.get("name", "")) for a in s.get("artists", []))
                if _is_bad_title(keyword, sname, artists):
                    continue
                if not _matches_query(keyword, sname, artists):
                    continue
                matched_songs.append(s)

            def _score_song(s: dict) -> int:
                sname = str(s.get("name", "")).lower()
                artists = "/".join(str(a.get("name", "")) for a in s.get("artists", [])).lower()
                full_str = f"{sname} {artists}"
                score = 0
                if not explicit_artist:
                    if any(h.lower() in full_str for h in FEMALE_HINTS):
                        score += 10
                    if any(h.lower() in full_str for h in MALE_HINTS):
                        score -= 20
                return score

            matched_songs.sort(key=_score_song, reverse=True)

            for song in matched_songs:
                sid = song.get("id")
                if not sid:
                    continue
                sname = str(song.get("name", ""))
                artists = "/".join(str(a.get("name", "")) for a in song.get("artists", []))
                vip_url, vip_tag = _get_netease_vip_url(sid, netease_cookie) if netease_cookie else ("", "")
                mp3_url = vip_url or f"http://music.163.com/song/media/outer/url?id={sid}.mp3"
                dl_headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"}
                if netease_cookie and not vip_url:
                    dl_headers["Cookie"] = netease_cookie
                dl_req = urllib.request.Request(mp3_url, headers=dl_headers)
                with _DIRECT_OPENER.open(dl_req, timeout=20) as dl_resp:
                    ctype = (dl_resp.headers.get("Content-Type") or "").lower()
                    if "text/html" in ctype:
                        vip_blocked_hits.append(f"{sname} - {artists} (ID:{sid})")
                        print(f"[sing_song] 网易云精确命中但版权受限跳过: {sname} - {artists} (ID:{sid})")
                        continue
                    content = dl_resp.read()
                if len(content) > 100000 and not content[:64].lstrip().startswith(b"<!DOCTYPE"):
                    with open(out_mp3, "wb") as f:
                        f.write(content)
                    src_label = f"网易云({vip_tag})" if vip_tag else "网易云公开"
                    if explicit_artist or _check_is_female_audio(out_mp3):
                        print(f"[sing_song] 已锁定{src_label}精确音源: {sname} - {artists} -> {out_mp3}")
                        return out_mp3
                    else:
                        if fallback_male_content is None:
                            fallback_male_content = content
                            fallback_male_desc = f"{sname} - {artists}"
        except Exception as e:
            print(f"[sing_song] 网易云检索({q_kw})异常: {e}")

    # 2. 精准兜底：去 B 站 / YouTube 检索，下载前必须核验真实标题/作者与关键词匹配
    yt_dlp_exe = shutil.which("yt-dlp") or "yt-dlp"
    if os.path.exists(yt_dlp_exe) or shutil.which("yt-dlp"):
        out_tpl = os.path.join(MUSIC_DIR, f"{safe}_female_raw.%(ext)s")
        verified_url = None
        verified_desc = ""

        # 2a. B 站候选核验（优先干净标准版，降权 3D 环绕/8D/变速/现场版）
        def _video_penalty(title: str, author: str) -> int:
            kw_low = keyword.lower()
            full_low = f"{title} {author}".lower()
            pen = 0
            for p in SOFT_PENALTY_HINTS:
                if p in full_low and p not in kw_low:
                    pen += 10
            return pen

        bili_candidates = _search_bilibili_candidates(keyword, prefer_female=not explicit_artist)
        verified_bili: list[tuple[int, str, str]] = []
        for url, title, author in bili_candidates:
            if not title:
                metas = _probe_ytdlp_meta(yt_dlp_exe, url)
                if metas:
                    title = str(metas[0].get("title", ""))
                    author = str(metas[0].get("uploader", "") or metas[0].get("channel", ""))
            if not title:
                continue
            if _is_bad_title(keyword, title, author):
                continue
            if _matches_query(keyword, title, author):
                pen = _video_penalty(title, author)
                verified_bili.append((pen, url, f"B站: {title} ({author})"))
                if pen == 0:
                    break
        if verified_bili:
            verified_bili.sort(key=lambda x: x[0])
            _, verified_url, verified_desc = verified_bili[0]

        # 2b. YouTube 候选核验（必须标题+频道严格匹配，同样优先干净标准版）
        if not verified_url:
            yt_q = keyword if explicit_artist else f"{keyword} 女声"
            yt_metas = _probe_ytdlp_meta(yt_dlp_exe, f"ytsearch5:{yt_q}")
            verified_yt: list[tuple[int, str, str]] = []
            for m in yt_metas:
                title = str(m.get("title", ""))
                author = str(m.get("uploader", "") or m.get("channel", ""))
                vid_url = m.get("webpage_url") or m.get("url")
                if not vid_url or not title:
                    continue
                if not str(vid_url).startswith("http"):
                    vid_url = f"https://www.youtube.com/watch?v={vid_url}"
                if _is_bad_title(keyword, title, author):
                    continue
                if _matches_query(keyword, title, author):
                    pen = _video_penalty(title, author)
                    verified_yt.append((pen, vid_url, f"YouTube: {title} ({author})"))
                    if pen == 0:
                        break
            if verified_yt:
                verified_yt.sort(key=lambda x: x[0])
                _, verified_url, verified_desc = verified_yt[0]

        if verified_url:
            try:
                print(f"[sing_song] 精确核验通过，开始下载 -> {verified_desc} | {verified_url}")
                subprocess.run(
                    [yt_dlp_exe, verified_url, "-f", "bestaudio", "-o", out_tpl, "--no-playlist"],
                    timeout=60,
                    check=False,
                )
                for ext in ("m4a", "mp3", "webm", "opus", "wav"):
                    cand = os.path.join(MUSIC_DIR, f"{safe}_female_raw.{ext}")
                    if os.path.exists(cand) and os.path.getsize(cand) > 50000:
                        return cand
            except Exception as e:
                print(f"[sing_song] yt-dlp 下载失败: {e}")

    # 3. 若前面网易云有精确命中且只是男声版，回退用这个精确版本
    if fallback_male_content:
        with open(out_mp3, "wb") as f:
            f.write(fallback_male_content)
        print(f"[sing_song] 未找到女声版，回退使用精确匹配的网易云音源: {fallback_male_desc} -> {out_mp3}")
        return out_mp3

    if vip_blocked_hits:
        print(
            f"[sing_song] 精确匹配的网易云歌曲均受版权限制无法直链下载（{'; '.join(vip_blocked_hits[:3])}），"
            "且 B站/YouTube 未找到标题精确匹配的版本，拒绝瞎凑数，已停止。"
        )
    else:
        print(f"[sing_song] 网易云/B站/YouTube 均未找到与《{keyword}》精确匹配的可下载音源，拒绝瞎凑数。")
    return None


CACHE_INDEX_FILE = os.path.join(MUSIC_DIR, "song_cache_index.json")
TEMP_STEM_PATTERNS = ("_chk.wav", "full_std_", "std_179", "enhanced_179", "sasi_std_", "sasi_cut_", "shenxuan_std_")


def _load_song_cache() -> dict:
    try:
        if os.path.exists(CACHE_INDEX_FILE):
            with open(CACHE_INDEX_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def _save_song_cache(cache: dict) -> None:
    try:
        os.makedirs(MUSIC_DIR, exist_ok=True)
        tmp = CACHE_INDEX_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CACHE_INDEX_FILE)
    except Exception:
        pass


def _cache_key(song_name: str) -> str:
    return re.sub(r"[\s《》「」『』【】()（）\-—–_/.,，、·!?！？:：]+", "", (song_name or "").lower())


def lookup_cached_cover(song_name: str) -> str | None:
    """命中已翻唱完成的星辉精品缓存（存在且 >80KB）直接秒发，免重跑 UVR + RVC。"""
    key = _cache_key(song_name)
    if not key:
        return None
    cache = _load_song_cache()
    entry = cache.get(key)
    if isinstance(entry, dict):
        p = entry.get("mp3") or ""
        if p and os.path.exists(p) and os.path.getsize(p) > 80_000:
            entry["hits"] = int(entry.get("hits") or 0) + 1
            entry["last_hit"] = int(__import__("time").time())
            _save_song_cache(cache)
            return p
    return None


def record_cached_cover(song_name: str, mp3_path: str, source_audio: str = "") -> None:
    key = _cache_key(song_name)
    if not key or not mp3_path or not os.path.exists(mp3_path) or os.path.getsize(mp3_path) < 80_000:
        return
    cache = _load_song_cache()
    cache[key] = {
        "name": song_name,
        "mp3": os.path.abspath(mp3_path),
        "source": source_audio,
        "size_mb": round(os.path.getsize(mp3_path) / 1024 / 1024, 2),
        "updated_at": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
        "hits": int((cache.get(key) or {}).get("hits") or 0) + 1,
    }
    _save_song_cache(cache)


def clean_temp_stems(max_age_days: float = 3.0) -> tuple[int, float]:
    """清理 music/ 下残留的临时干声与中间转换 .wav（绝不动 .pth 模型、脚本或成品翻唱）。"""
    import time as _t
    cutoff = _t.time() - max_age_days * 86400.0
    removed = 0
    freed = 0
    if not os.path.isdir(MUSIC_DIR):
        return 0, 0.0
    for fn in os.listdir(MUSIC_DIR):
        low = fn.lower()
        if low.endswith((".pth", ".py", ".json", ".txt")):
            continue
        if not any(pat in low for pat in TEMP_STEM_PATTERNS):
            continue
        fp = os.path.join(MUSIC_DIR, fn)
        try:
            if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                sz = os.path.getsize(fp)
                os.remove(fp)
                removed += 1
                freed += sz
        except Exception:
            continue
    return removed, round(freed / 1024 / 1024, 1)


def _download_direct_url(url: str) -> str | None:
    """支持直接甩 B站 / 网易云 / YouTube 链接精准点歌，绝不抓错歌。"""
    u = (url or "").strip()
    if not re.match(r"^https?://", u, re.I):
        return None
    os.makedirs(MUSIC_DIR, exist_ok=True)
    # 1. 网易云单曲链接直下
    m163 = re.search(r"music\.163\.com/.*[?&]id=(\d+)", u)
    if m163:
        sid = m163.group(1)
        out_mp3 = os.path.join(MUSIC_DIR, f"url_163_{sid}_female_raw.mp3")
        if os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 50000:
            return out_mp3
        try:
            cookie_str = _load_netease_cookie()
            dl_url, _ = _get_netease_vip_url(sid, cookie_str)
            if dl_url:
                req = urllib.request.Request(dl_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = r.read()
                if len(data) > 50000:
                    with open(out_mp3, "wb") as f:
                        f.write(data)
                    print(f"[sing_song] 网易云直链下载成功: {out_mp3}")
                    return out_mp3
        except Exception as exc:
            print(f"[sing_song] 网易云直链下载跳过: {exc}")

    # 2. 通用 yt-dlp 直链下载 (B站 / b23.tv / YouTube / SoundCloud 等)
    yt_dlp_exe = shutil.which("yt-dlp") or "yt-dlp"
    if yt_dlp_exe and os.path.exists(yt_dlp_exe):
        import hashlib
        h = hashlib.md5(u.encode("utf-8")).hexdigest()[:10]
        out_tpl = os.path.join(MUSIC_DIR, f"url_{h}_female_raw.%(ext)s")
        for ext in ("m4a", "mp3", "webm", "opus", "wav"):
            cand = os.path.join(MUSIC_DIR, f"url_{h}_female_raw.{ext}")
            if os.path.exists(cand) and os.path.getsize(cand) > 50000:
                return cand
        print(f"[sing_song] 正在通过链接直下音源 -> {u}")
        subprocess.run([yt_dlp_exe, u, "-f", "bestaudio", "-o", out_tpl, "--no-playlist"], timeout=90, check=False)
        for ext in ("m4a", "mp3", "webm", "opus", "wav"):
            cand = os.path.join(MUSIC_DIR, f"url_{h}_female_raw.{ext}")
            if os.path.exists(cand) and os.path.getsize(cand) > 50000:
                return cand
    return None


def main():
    if len(sys.argv) < 2:
        print("Usage: python sing_song.py <song_name_or_url_or_file> [--full] [--style auto|ballad|pop|upbeat] [--engine yingmusic|seedvc|rvc] [--key KEY] [--start START] [--duration DURATION] [--search-only] [--force] [--list-cache] [--clean-temp]")
        sys.exit(1)

    if sys.argv[1] == "--list-cache":
        cache = _load_song_cache()
        if not cache:
            print("[sing_song] 成品翻唱缓存为空")
        for k, v in cache.items():
            exists = os.path.exists(v.get("mp3", ""))
            print(f"  - {v.get('name', k)} | {v.get('size_mb', 0)}MB | hits={v.get('hits', 0)} | {'OK' if exists else 'MISSING'} | {v.get('mp3', '')}")
        sys.exit(0)

    if sys.argv[1] == "--clean-temp":
        cnt, mb = clean_temp_stems(max_age_days=1.0)
        print(f"[sing_song] 已清理 {cnt} 个中间临时干声文件，释放 {mb} MB")
        sys.exit(0)

    target = sys.argv[1]
    extra_args = sys.argv[2:]
    search_only = "--search-only" in extra_args
    force_rerender = "--force" in extra_args
    full_song = "--full" in extra_args
    extra_args = [a for a in extra_args if a not in ("--search-only", "--force", "--full")]

    # 若未指定自定义剪辑/变调/风格/引擎参数且未强制重唱，优先命中已翻唱成品缓存秒发
    has_custom_opts = full_song or any(a in extra_args for a in ("--key", "-key", "--start", "-start", "--ref", "--duration", "-duration", "--style", "--engine"))
    if not search_only and not force_rerender and not has_custom_opts:
        cached_mp3 = lookup_cached_cover(target)
        if cached_mp3:
            print(f"[星辉带伴奏翻唱流水线 成功] 命中成品缓存秒发: {cached_mp3}")
            sys.exit(0)

    audio_path = _download_direct_url(target) if re.match(r"^https?://", target.strip(), re.I) else _find_local_song(target)
    if not audio_path:
        print(f"[sing_song] 正在全网精确搜寻《{target}》的音源...")
        audio_path = _auto_fetch_song(target)
    if not audio_path:
        print(f"未找到或无法下载精确匹配的音频文件: {target}")
        sys.exit(1)

    if search_only:
        print(f"[sing_song] --search-only 完成，命中文件: {audio_path}")
        sys.exit(0)

    env = os.environ.copy()

    # 双模式：默认 75s 黄金副歌高潮段（开口即高潮、渲染飞快）；传 --full 时跑整首（上限 270s）
    if "--duration" not in extra_args and "-duration" not in extra_args:
        if full_song:
            try:
                ff = shutil.which("ffmpeg") or (os.getenv("FFMPEG_EXE") or "ffmpeg")
                probe = subprocess.run([ff, "-i", audio_path], capture_output=True, text=True, timeout=20)
                m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", probe.stderr or "")
                if m:
                    total = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                    extra_args += ["--duration", str(min(270, max(30, int(total))))]
                    print(f"[sing_song] --full 整首模式，截取秒数 {extra_args[-1]}s")
            except Exception as e:
                print(f"[sing_song] 取时长失败，用默认: {e}")
        else:
            extra_args += ["--duration", "75"]
            print("[sing_song] 黄金副歌高潮模式 (75s，需整首可加 --full)")

    cmd = [RUNTIME_PYTHON, SING_PY, audio_path] + extra_args
    print(f"[sing_song] 启动唱歌流水线: {' '.join(cmd)}")
    ret = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if ret.stdout:
        print(ret.stdout, end="")
    if ret.stderr:
        print(ret.stderr, file=sys.stderr, end="")
    if ret.returncode == 0 and ret.stdout:
        for ln in ret.stdout.splitlines():
            if "成功]" in ln and ":" in ln:
                out_mp3 = ln.split(":", 1)[1].strip()
                if os.path.exists(out_mp3):
                    record_cached_cover(target, out_mp3, source_audio=audio_path)
                    break
    # 顺手清理超过 3 天的临时中间干声文件
    try:
        clean_temp_stems(max_age_days=3.0)
    except Exception:
        pass
    sys.exit(ret.returncode)


if __name__ == "__main__":
    main()
