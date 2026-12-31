# -*- coding: utf-8 -*-
r"""
星辉通用网页 & X(Twitter) 推文读取器 (web_reader.py)
专门解决后台无头会话无法打开内置 webview 浏览器导致 X 推文或网页链接“点不开”的问题。
所有缓存图片一律存在 D 盘 data\web_cache，严禁写入 C 盘。

用法:
  python "web_reader.py" "https://x.com/kimmonismus/status/2131138586368176540"
  python "web_reader.py" "https://example.com/article"
"""
from __future__ import annotations

import xh_config as xc

import html
import json
import os
import re
import sys
import urllib.parse
import requests

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

CACHE_DIR = str(xc.ROOT / "data/web_cache")
WEB_CACHE_MAX_FILES = 120
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
)


def _prune_web_cache() -> None:
    try:
        if not os.path.isdir(CACHE_DIR):
            return
        files = [
            (os.path.getmtime(os.path.join(CACHE_DIR, f)), os.path.join(CACHE_DIR, f))
            for f in os.listdir(CACHE_DIR)
            if os.path.isfile(os.path.join(CACHE_DIR, f))
        ]
        if len(files) > WEB_CACHE_MAX_FILES:
            files.sort()
            for _, old in files[: len(files) - WEB_CACHE_MAX_FILES]:
                try:
                    os.remove(old)
                except Exception:
                    pass
    except Exception:
        pass


def _req_get_retry(url: str, headers: dict | None = None, timeout: int = 12, retries: int = 2):
    import time as _t
    hdrs = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if headers:
        hdrs.update(headers)
    last_exc = None
    for i in range(retries + 1):
        try:
            r = requests.get(url, headers=hdrs, timeout=timeout)
            if r.status_code in (429, 502, 503, 504) and i < retries:
                _t.sleep(0.8 * (i + 1))
                continue
            return r
        except Exception as exc:
            last_exc = exc
            if i < retries:
                _t.sleep(0.6 * (i + 1))
    if last_exc:
        raise last_exc
    return None


def _download_image(url: str, filename: str) -> str | None:
    os.makedirs(CACHE_DIR, exist_ok=True)
    out_path = os.path.join(CACHE_DIR, filename)
    try:
        r = _req_get_retry(url, timeout=15, retries=1)
        if r and r.status_code == 200 and len(r.content) > 1000:
            with open(out_path, "wb") as f:
                f.write(r.content)
            _prune_web_cache()
            return out_path
    except Exception:
        pass
    return None


def _parse_x_url(url: str) -> tuple[str, str] | None:
    # 先处理 t.co 短链
    if re.match(r"^https?://t\.co/", url, re.I):
        try:
            r = requests.head(url, headers={"User-Agent": UA}, allow_redirects=True, timeout=10)
            url = r.url
        except Exception:
            pass
    m = re.search(
        r"https?://(?:www\.|mobile\.)?(?:x|twitter|fxtwitter|vxtwitter|fixupx)\.com/([^/?#]+)/status(?:es)?/(\d+)",
        url,
        re.I,
    )
    if m:
        return m.group(1), m.group(2)
    m2 = re.search(r"https?://(?:www\.)?(?:x|twitter)\.com/i/web/status/(\d+)", url, re.I)
    if m2:
        return "i", m2.group(1)
    return None


def _format_fx_tweet(tweet: dict, prefix: str = "") -> tuple[list[str], list[str]]:
    lines: list[str] = []
    img_paths: list[str] = []

    author = tweet.get("author") or {}
    aname = author.get("name") or ""
    screen = author.get("screen_name") or ""
    created = tweet.get("created_at") or ""
    tid = str(tweet.get("id") or "tweet")
    lines.append(f"{prefix}作者: {aname} (@{screen})")
    if created:
        lines.append(f"{prefix}时间: {created}")

    text = (tweet.get("text") or "").strip()
    if text:
        lines.append(f"{prefix}正文:\n{text}")

    # 支持 X Article 长文
    article = tweet.get("article")
    if isinstance(article, dict):
        atitle = (article.get("title") or "").strip()
        aprev = (article.get("preview_text") or "").strip()
        if atitle:
            lines.append(f"{prefix}长文标题: {atitle}")
        if aprev:
            lines.append(f"{prefix}长文摘要: {aprev}")
        blocks = (article.get("content") or {}).get("blocks") or []
        if blocks:
            body_parts = [str(b.get("text", "")).strip() for b in blocks if str(b.get("text", "")).strip()]
            if body_parts:
                full_body = "\n".join(body_parts)
                lines.append(f"{prefix}长文正文:\n{full_body[:3000]}")

    stats = []
    for k, label in [("likes", "赞"), ("retweets", "转"), ("replies", "评"), ("views", "看")]:
        v = tweet.get(k)
        if v is not None:
            stats.append(f"{label}{v}")
    if stats:
        lines.append(f"{prefix}互动: {' / '.join(stats)}")

    media = tweet.get("media") or {}
    photos = media.get("photos") or []
    videos = media.get("videos") or []
    idx = 0
    for ph in photos[:4]:
        u = ph.get("url")
        if u:
            idx += 1
            local = _download_image(u, f"x_{tid}_{idx}.jpg")
            if local:
                img_paths.append(local)
                lines.append(f"{prefix}配图{idx} (请用 read_file 查看): {local}")
            else:
                lines.append(f"{prefix}配图{idx} URL: {u}")
    for vd in videos[:2]:
        thumb = vd.get("thumbnail_url")
        vurl = vd.get("url")
        if thumb:
            idx += 1
            local = _download_image(thumb, f"x_{tid}_vid_{idx}.jpg")
            if local:
                img_paths.append(local)
                lines.append(f"{prefix}视频封面{idx} (请用 read_file 查看): {local}")
        if vurl:
            lines.append(f"{prefix}视频直链: {vurl}")

    quote = tweet.get("quote")
    if isinstance(quote, dict) and quote:
        lines.append(f"{prefix}--- 引用推文 ---")
        qlines, qimgs = _format_fx_tweet(quote, prefix=prefix + "  ")
        lines.extend(qlines)
        img_paths.extend(qimgs)

    return lines, img_paths


def read_x_tweet(user: str, tid: str) -> str | None:
    # 1. fxtwitter API
    try:
        api = f"https://api.fxtwitter.com/{user}/status/{tid}"
        r = requests.get(api, headers={"User-Agent": UA}, timeout=12)
        if r.status_code == 200:
            data = r.json()
            tweet = data.get("tweet")
            if isinstance(tweet, dict) and tweet:
                lines, _ = _format_fx_tweet(tweet)
                return "=== X 推文内容 (fxtwitter) ===\n" + "\n".join(lines)
    except Exception as e:
        print(f"[web_reader] fxtwitter 异常: {e}", file=sys.stderr)

    # 2. vxtwitter API 兜底
    try:
        api2 = f"https://api.vxtwitter.com/{user}/status/{tid}"
        r2 = requests.get(api2, headers={"User-Agent": UA}, timeout=12)
        if r2.status_code == 200:
            d = r2.json()
            if d.get("text") or d.get("user_name"):
                out = [
                    "=== X 推文内容 (vxtwitter) ===",
                    f"作者: {d.get('user_name', '')} (@{d.get('user_screen_name', '')})",
                    f"时间: {d.get('date', '')}",
                    f"正文:\n{d.get('text', '')}",
                ]
                for i, mu in enumerate((d.get("mediaURLs") or [])[:4], 1):
                    if any(ext in mu.lower() for ext in (".jpg", ".jpeg", ".png", ".webp")):
                        local = _download_image(mu, f"x_{tid}_vx_{i}.jpg")
                        if local:
                            out.append(f"配图{i} (请用 read_file 查看): {local}")
                    else:
                        out.append(f"媒体{i}: {mu}")
                return "\n".join(out)
    except Exception as e:
        print(f"[web_reader] vxtwitter 异常: {e}", file=sys.stderr)

    return None


def _is_qq_channel_url(url: str) -> bool:
    return bool(re.search(r"https?://(?:[\w-]+\.)?pd\.qq\.com/", url, re.I))


def _extract_qqch_rich_text(rich_obj: dict | None) -> str:
    if not isinstance(rich_obj, dict):
        return ""
    md = (rich_obj.get("source_markdown") or "").strip()
    if md:
        return md
    parts: list[str] = []
    for item in rich_obj.get("contents") or []:
        if not isinstance(item, dict):
            continue
        tc = item.get("text_content")
        if isinstance(tc, dict) and tc.get("text"):
            parts.append(str(tc["text"]))
            continue
        uc = item.get("url_content")
        if isinstance(uc, dict):
            txt = uc.get("display_text") or uc.get("url")
            if txt:
                parts.append(str(txt))
            continue
        topc = item.get("topic_content")
        if isinstance(topc, dict) and topc.get("topic_name"):
            parts.append(f"#{topc['topic_name']}#")
            continue
        atc = item.get("at_content")
        if isinstance(atc, dict) and atc.get("text"):
            parts.append(str(atc["text"]))
    return "".join(parts).strip()


def read_qq_channel(url: str) -> str | None:
    """免登录读取腾讯频道 (pd.qq.com) 公开分享帖全文、全部配图、视频及公开前排评论。"""
    import time as _t
    feed_payload: dict = {}
    dom_fallback: dict = {}

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page(user_agent=UA, locale="zh-CN")

            def _on_resp(resp):
                if "GetFeedDetail" in resp.url and "json" not in feed_payload:
                    try:
                        feed_payload["json"] = resp.json()
                    except Exception:
                        pass

            page.on("response", _on_resp)
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            for _ in range(16):
                if "json" in feed_payload:
                    page.wait_for_timeout(400)
                    break
                page.wait_for_timeout(500)
            if "json" not in feed_payload:
                dom_fallback["title"] = page.title()
                dom_fallback["body"] = page.evaluate(
                    "() => (document.body && document.body.innerText) ? document.body.innerText : ''"
                )
                dom_fallback["imgs"] = page.evaluate(
                    "() => Array.from(document.querySelectorAll('img')).map(i => i.src).filter(s => s && s.includes('channel.qpic.cn'))"
                )
            b.close()
    except Exception as e:
        print(f"[web_reader] 腾讯频道通道异常: {e}", file=sys.stderr)
        return None

    feed = ((feed_payload.get("json") or {}).get("data") or {}).get("feed") or {}
    if not feed:
        # 若未触发 GetFeedDetail，走 DOM 全量提取（支持多图帖与纯文字+评论帖）
        dom_imgs = list(dict.fromkeys(dom_fallback.get("imgs") or []))
        raw_body = (dom_fallback.get("body") or "").strip()
        if not dom_imgs and len(raw_body) < 40:
            return None
        # 裁掉腾讯频道网页版左侧固定导航栏噪音
        for marker in ("加入频道\n", "参与互动交流\n\n登录\n"):
            if marker in raw_body:
                raw_body = raw_body.split(marker, 1)[-1].strip()
                break
        fid = str(int(_t.time()))
        lines = [
            "=== 腾讯频道帖子 (免登录通道) ===",
            f"标题: {dom_fallback.get('title') or ''}",
            f"链接: {url}",
        ]
        body = re.sub(r"\n{3,}", "\n\n", raw_body)
        if body:
            lines.append(f"正文与评论:\n{body[:3000]}")
        if dom_imgs:
            lines.append(f"共 {len(dom_imgs)} 张配图:")
            for idx, iu in enumerate(dom_imgs[:12], 1):
                local = _download_image(iu, f"qqch_{fid}_{idx}.jpg")
                if local:
                    lines.append(f"配图{idx} (请用 read_file 查看): {local}")
                else:
                    lines.append(f"配图{idx} URL: {iu}")
        return "\n".join(lines)

    raw_fid = str(feed.get("id") or int(_t.time()))
    safe_fid = re.sub(r"[^A-Za-z0-9_-]+", "", raw_fid)[-24:] or str(int(_t.time()))

    ch_info = feed.get("channelInfo") or {}
    guild_name = (ch_info.get("guild_name") or "").strip()
    sub_name = (ch_info.get("name") or "").strip()
    poster = feed.get("poster") or {}
    author = (poster.get("nick") or "").strip()
    title_txt = _extract_qqch_rich_text(feed.get("title"))
    body_txt = _extract_qqch_rich_text(feed.get("contents"))

    lines = ["=== 腾讯频道帖子 (免登录全图通道) ==="]
    if guild_name:
        lines.append(f"频道: {guild_name}" + (f" / {sub_name}" if sub_name else ""))
    if author:
        lines.append(f"作者: {author}")
    ctime = feed.get("createTime")
    if ctime:
        try:
            lines.append("发布时间: " + _t.strftime("%Y-%m-%d %H:%M", _t.localtime(int(ctime))))
        except Exception:
            pass
    if title_txt:
        lines.append(f"标题: {title_txt}")
    if body_txt and body_txt != title_txt:
        lines.append(f"正文:\n{body_txt[:3000]}")

    stats = []
    vinfo = feed.get("visitorInfo") or {}
    if vinfo.get("viewCount") is not None:
        stats.append(f"浏览{vinfo['viewCount']}")
    if feed.get("total_like") is not None:
        stats.append(f"赞{feed['total_like']}")
    if feed.get("commentCount") is not None:
        stats.append(f"评{feed['commentCount']}")
    if feed.get("total_collect") is not None:
        stats.append(f"藏{feed['total_collect']}")
    if stats:
        lines.append("互动: " + " / ".join(stats))

    images = feed.get("images") or []
    if images:
        lines.append(f"共 {len(images)} 张配图:")
        for idx, im in enumerate(images[:12], 1):
            iu = (im.get("picUrl") or "").strip()
            if not iu:
                for vi in im.get("vecImageUrl") or []:
                    if isinstance(vi, dict) and vi.get("url"):
                        iu = str(vi["url"]).strip()
                        break
            if iu:
                local = _download_image(iu, f"qqch_{safe_fid}_{idx}.jpg")
                if local:
                    lines.append(f"配图{idx} (请用 read_file 查看): {local}")
                else:
                    lines.append(f"配图{idx} URL: {iu}")
        if len(images) > 12:
            lines.append(f"(其余 {len(images) - 12} 张图片已省略，最多自动落盘前 12 张)")

    videos = feed.get("videos") or []
    for idx, vd in enumerate(videos[:2], 1):
        if not isinstance(vd, dict):
            continue
        vurl = (vd.get("playUrl") or vd.get("url") or "").strip()
        cover = (vd.get("cover") or {}).get("picUrl") or ""
        if cover:
            local = _download_image(cover, f"qqch_{safe_fid}_vid_{idx}.jpg")
            if local:
                lines.append(f"视频封面{idx} (请用 read_file 查看): {local}")
        if vurl:
            lines.append(f"视频直链{idx}: {vurl}")

    comments = feed.get("vecComment") or []
    if comments:
        c_lines = []
        for cm in comments[:5]:
            if not isinstance(cm, dict):
                continue
            cnick = ((cm.get("postUser") or {}).get("nick") or "网友").strip()
            ctxt = _extract_qqch_rich_text(cm.get("content"))
            if ctxt:
                c_lines.append(f"- {cnick}: {ctxt[:150]}")
        if c_lines:
            lines.append("公开前排评论:\n" + "\n".join(c_lines))

    return "\n".join(lines)


def _html_to_text(raw_html: str) -> tuple[str, str]:
    title_m = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
    title = html.unescape(re.sub(r"\s+", " ", title_m.group(1))).strip() if title_m else ""
    cleaned = re.sub(r"<(script|style|noscript|svg|header|footer|nav)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    cleaned = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</h[1-6]>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in cleaned.splitlines()]
    lines = [ln for ln in lines if ln]
    return title, "\n".join(lines)


def read_generic_web(url: str) -> str:
    # 0. GitHub 仓库主页快速走 raw README 优先（更快更干净）
    gh_m = re.match(r"^https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/?$", url.strip())
    if gh_m:
        owner, repo = gh_m.group(1), gh_m.group(2)
        for br in ("main", "master"):
            try:
                rg = _req_get_retry(f"https://raw.githubusercontent.com/{owner}/{repo}/{br}/README.md", timeout=8, retries=0)
                if rg and rg.status_code == 200 and len(rg.text.strip()) > 80:
                    return f"=== GitHub 仓库 README ({owner}/{repo}) ===\nURL: {url}\n正文:\n{rg.text.strip()[:3800]}"
            except Exception:
                pass

    # 1. 直接 requests 抓取（带重试退避）
    try:
        r = _req_get_retry(url, timeout=12, retries=2)
        if r and r.status_code == 200 and "text/html" in (r.headers.get("Content-Type") or "").lower():
            r.encoding = r.apparent_encoding or "utf-8"
            title, text = _html_to_text(r.text)
            if len(text) >= 180 and "enable javascript" not in text.lower()[:300]:
                return f"=== 网页内容 ===\n标题: {title}\nURL: {url}\n正文:\n{text[:3500]}"
    except Exception as e:
        print(f"[web_reader] 直连异常: {e}", file=sys.stderr)

    # 2. r.jina.ai 阅读器兜底
    try:
        jina_url = f"https://r.jina.ai/{url}"
        r2 = _req_get_retry(jina_url, timeout=15, retries=1)
        if r2 and r2.status_code == 200 and len(r2.text.strip()) >= 80:
            return f"=== 网页内容 (Jina Reader) ===\n{r2.text.strip()[:3800]}"
    except Exception as e:
        print(f"[web_reader] jina 异常: {e}", file=sys.stderr)

    # 3. 本地无头 Playwright 兜底
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            page = b.new_page(user_agent=UA, locale="zh-CN")
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(2000)
            title = page.title()
            body = page.evaluate("() => (document.body && document.body.innerText) ? document.body.innerText : ''")
            b.close()
            body = re.sub(r"\n{3,}", "\n\n", (body or "").strip())
            if body:
                return f"=== 网页内容 (Headless Browser) ===\n标题: {title}\nURL: {url}\n正文:\n{body[:3500]}"
    except Exception as e:
        print(f"[web_reader] playwright 异常: {e}", file=sys.stderr)

    return f"ERROR: 无法读取该链接内容 ({url})"


def _archive_web_result(url: str, text: str) -> None:
    if not text or text.startswith("ERROR:"):
        return
    try:
        import chat_archive
        chat_archive.archive_event("web_read", url, text, meta={"url": url, "source": "web_reader"})
    except Exception:
        pass


def _sanitize_web_output(text: str) -> str:
    if not text or text.startswith("ERROR:"):
        return text
    try:
        from safety_guard import sanitize_untrusted_input
        res = sanitize_untrusted_input(text, source="web_reader", wrap_boundary=True)
        return res.text
    except Exception:
        return text


def main():
    if len(sys.argv) < 2:
        print("用法: python web_reader.py <URL>")
        sys.exit(1)
    url = sys.argv[1].strip()
    # 自动剥离聊天消息里紧贴在 URL 末尾的中文与全角标点（如 "https://arxiv.org/abs/2612.38354看"）
    _um = re.match(r"^(https?://[^\s<>\"'\u4e00-\u9fff，。！？\]）】]+)", url)
    if _um:
        url = _um.group(1).rstrip(".,;:!?)]）")
    x_info = _parse_x_url(url)
    if x_info:
        user, tid = x_info
        res = read_x_tweet(user, tid)
        if res:
            _archive_web_result(url, res)
            print(_sanitize_web_output(res))
            return
    if _is_qq_channel_url(url):
        qqch_res = read_qq_channel(url)
        if qqch_res:
            _archive_web_result(url, qqch_res)
            print(_sanitize_web_output(qqch_res))
            return
    out = read_generic_web(url)
    _archive_web_result(url, out)
    print(_sanitize_web_output(out))


if __name__ == "__main__":
    main()
