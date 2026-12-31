# -*- coding: utf-8 -*-
r"""
星辉 QQ 空间（朋友圈/说说）社交引擎 (qzone_social.py)
支持：
1. 发空间说说 (支持纯文字或附带本地图片):
   python "qzone_social.py" post "动态正文" --image "图片路径"
2. 给指定好友最新说说点赞与评论:
   python "qzone_social.py" comment 100000001 "生日快乐" --like
"""
from __future__ import annotations

import xh_config as xc

import argparse
import datetime
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.request
from playwright.sync_api import sync_playwright

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
BASE_DIR = str(xc.ROOT)
BOT_UIN = str(xc.config().get("bot_qq") or 0)

def _sanitize_public_text(text: str) -> str:
    from safety_guard import sanitize_public_text
    res = sanitize_public_text(text, channel="qzone", strict_raise=True)
    return res.text


def _get_qzone_cookies(domain: str = "h5.qzone.qq.com") -> list[dict]:
    req = urllib.request.Request(
        xc.onebot_url() + "/get_credentials",
        data=json.dumps({"domain": domain}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with _DIRECT_OPENER.open(req, timeout=6) as resp:
        cookie_str = json.loads(resp.read().decode("utf-8"))["data"]["cookies"]
    pw_cookies = []
    for part in cookie_str.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            dom = ".qzone.qq.com" if k in ("p_skey", "p_uin", "pt4_token", "qzone_check", "tgw_l7_route") else ".qq.com"
            pw_cookies.append({"name": k, "value": v, "domain": dom, "path": "/"})
    return pw_cookies


def post_shuoshuo(text: str, image_path: str | None = None) -> bool:
    clean_text = _sanitize_public_text(text)
    pw_cookies = _get_qzone_cookies("h5.qzone.qq.com")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
        ctx = browser.new_context(
            viewport={"width": 412, "height": 915},
            user_agent="Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/124.0.0.0 Mobile Safari/537.36",
        )
        ctx.add_cookies(pw_cookies)
        page = ctx.new_page()

        post_ok = {"done": False, "resp": ""}

        def on_resp(r):
            if r.request.method == "POST" and ("publish" in r.url.lower() or "emotion" in r.url.lower() or "mood" in r.url.lower()):
                try:
                    txt = r.text()
                    print("[Qzone POST]", r.status, r.url[:90], txt[:200])
                    if '"ret":0' in txt or '"code":0' in txt:
                        post_ok["done"] = True
                        post_ok["resp"] = txt[:200]
                except Exception:
                    pass

        page.on("response", on_resp)
        page.goto("https://h5.qzone.qq.com/mqzone/index", wait_until="domcontentloaded", timeout=20000)
        time.sleep(3.5)

        # 点击“说点什么吧” / 写说说入口
        trigger = page.locator('text=/说点什么|写说说|发说说/').first
        if trigger.is_visible(timeout=4000):
            trigger.click()
            time.sleep(1.5)
        else:
            # 备用入口：右上角或底部加号/写说说图标
            page.goto("https://h5.qzone.qq.com/mqzone/mood", wait_until="domcontentloaded", timeout=20000)
            time.sleep(2.5)

        ta = page.locator('textarea:visible, [contenteditable="true"]:visible').first
        ta.click()
        ta.fill(clean_text)
        time.sleep(0.5)

        if image_path and os.path.exists(image_path):
            upload_path = os.path.abspath(image_path)
            # 若为超大 PNG (>1.2MB)，在 D 盘临时转为高质量 JPG，避免 H5 空间上传超时卡在“请稍候”
            try:
                if upload_path.lower().endswith(".png") and os.path.getsize(upload_path) > 1_200_000:
                    from PIL import Image
                    tmp_jpg = os.path.join(BASE_DIR, "data", "qzone_upload_tmp.jpg")
                    with Image.open(upload_path) as im:
                        im.convert("RGB").save(tmp_jpg, "JPEG", quality=92, optimize=True)
                    upload_path = tmp_jpg
            except Exception:
                pass
            file_inputs = page.locator('input[type="file"]')
            if file_inputs.count() > 0:
                file_inputs.first.set_input_files(upload_path)
                print(f"[Qzone 上传图片] 已挂载: {upload_path}")
                time.sleep(2.0)
                try:
                    page.locator("text=请稍候").wait_for(state="hidden", timeout=20000)
                except Exception:
                    pass
                time.sleep(1.5)
            # 顺手尝试开启“上传高清图”开关，提升空间画质与公域推荐质量
            try:
                hd_row = page.locator("text=上传高清图").first
                if hd_row.is_visible(timeout=1500):
                    hd_toggle = page.locator('input[type="checkbox"], [role="switch"], .switch, .ui-switch').last
                    if hd_toggle.is_visible(timeout=1000):
                        hd_toggle.click()
                        time.sleep(0.3)
            except Exception:
                pass

        send_btn = page.locator('button:has-text("发表"):visible, a:has-text("发表"):visible, span:has-text("发表"):visible, button:has-text("发布"):visible, a:has-text("发布"):visible').first
        send_btn.click()
        # 轮询等待 publish_mood 回执（最多 20 秒），绝不在“请稍候”上传图片中途提前关浏览器！
        deadline = time.time() + 20.0
        while not post_ok["done"] and time.time() < deadline:
            time.sleep(0.5)
        time.sleep(1.0)

        shot = str(xc.ROOT / "data/qzone_post_latest.png")
        os.makedirs(os.path.dirname(shot), exist_ok=True)
        page.screenshot(path=shot)
        browser.close()
        if post_ok["done"]:
            try:
                _today = datetime.datetime.now().strftime("%Y-%m-%d")
                _st = {}
                if os.path.exists(QZONE_DAILY_STATE):
                    with open(QZONE_DAILY_STATE, "r", encoding="utf-8") as _f:
                        _st = json.load(_f)
                if _st.get("last_posted_date") != _today:
                    _st["last_posted_date"] = _today
                    os.makedirs(os.path.dirname(QZONE_DAILY_STATE), exist_ok=True)
                    with open(QZONE_DAILY_STATE, "w", encoding="utf-8") as _f:
                        json.dump(_st, _f, ensure_ascii=False, indent=2)
            except Exception:
                pass
        return post_ok["done"]


QZONE_IMG_CACHE_DIR = os.path.join(BASE_DIR, "data", "qzone_img_cache")


def _download_qzone_images(urls: list[str], prefix: str, max_count: int = 2) -> list[str]:
    """将 QQ 空间动态配图（m.qpic.cn 等）下载到本地缓存，供模型 read_file 看图后再评论/回复。"""
    if not urls:
        return []
    os.makedirs(QZONE_IMG_CACHE_DIR, exist_ok=True)
    saved: list[str] = []
    seen_u: set[str] = set()
    for idx, raw_u in enumerate(urls, 1):
        u = (raw_u or "").strip()
        if not u or u in seen_u:
            continue
        if u.startswith("//"):
            u = "https:" + u
        if not u.startswith("http"):
            continue
        if any(skip in u.lower() for skip in ("qlogo", "qzonestyle", "emoji", "avatar", "head")):
            continue
        seen_u.add(u)
        try:
            req = urllib.request.Request(
                u,
                headers={
                    "User-Agent": "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/124.0.0.0 Mobile Safari/537.36",
                    "Referer": "https://h5.qzone.qq.com/",
                },
            )
            with _DIRECT_OPENER.open(req, timeout=8) as resp:
                data = resp.read()
            if len(data) < 2048:
                continue
            ext = ".png" if data[:8].startswith(b"\x89PNG") else (".webp" if data[:4] == b"RIFF" else ".jpg")
            out_path = os.path.join(QZONE_IMG_CACHE_DIR, f"{prefix}_{len(saved)+1}{ext}")
            with open(out_path, "wb") as f:
                f.write(data)
            saved.append(out_path)
            if len(saved) >= max_count:
                break
        except Exception:
            continue
    return saved


def _extract_top_post_with_images(page) -> tuple[str, str, list[str]]:
    """提取好友空间主页第一条可见动态的稳定指纹、文本与配图 URL 列表。"""
    import hashlib
    info = page.evaluate("""() => {
        const cards = Array.from(document.querySelectorAll('li, article, .feed, [data-tid], .f-single'));
        for (const el of cards) {
            const txt = (el.innerText || '').trim();
            if (txt.length >= 4 && (txt.includes('评论') || txt.includes('赞'))) {
                const tid = el.getAttribute('data-tid') || el.getAttribute('data-key') || '';
                const imgs = [];
                for (const im of el.querySelectorAll('img')) {
                    const s = im.getAttribute('data-src') || im.getAttribute('src') || '';
                    if (s && !s.includes('qlogo') && !s.includes('qzonestyle')) imgs.push(s);
                }
                for (const bg of el.querySelectorAll('[style*="background-image"], [data-bg], [data-img]')) {
                    const st = bg.getAttribute('style') || '';
                    const m = st.match(/url\\(["']?([^"')]+)["']?\\)/);
                    const u = (m ? m[1] : '') || bg.getAttribute('data-bg') || bg.getAttribute('data-img') || '';
                    if (u && !u.includes('qlogo') && !u.includes('qzonestyle')) imgs.push(u);
                }
                return { tid, text: txt.slice(0, 360), imgs: Array.from(new Set(imgs)).slice(0, 4) };
            }
        }
        return { tid: '', text: '', imgs: [] };
    }""")
    latest_text = (info.get("text") or "").strip()
    tid = (info.get("tid") or "").strip()
    img_urls = list(info.get("imgs") or [])
    if tid:
        raw_key = tid
    else:
        head = re.split(r"\n\s*转发\s+赞\s+评论", latest_text, maxsplit=1)[0]
        clean_lines = []
        for idx, ln in enumerate(head.splitlines()):
            s = ln.strip()
            if not s:
                continue
            if idx <= 2 and re.match(r"^(刚刚|\d+分钟前|\d+小时前|\d{1,2}:\d{2}|今天|昨天|前天|\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2})\b", s):
                continue
            clean_lines.append(s)
        raw_key = "\n".join(clean_lines)[:120]
    sig = hashlib.sha1(raw_key.encode("utf-8", errors="ignore")).hexdigest()[:16] if raw_key else ""
    return sig, latest_text, img_urls


def _extract_top_post(page) -> tuple[str, str]:
    sig, latest_text, _ = _extract_top_post_with_images(page)
    return sig, latest_text


def comment_friend(target_uin: str, text: str, do_like: bool = False, expect_sig: str = "") -> bool:
    clean_text = _sanitize_public_text(text)
    pw_cookies = _get_qzone_cookies("h5.qzone.qq.com")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
        ctx = browser.new_context(
            viewport={"width": 412, "height": 915},
            has_touch=True,
            is_mobile=True,
            user_agent="Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/124.0.0.0 Mobile Safari/537.36",
        )
        ctx.add_cookies(pw_cookies)
        page = ctx.new_page()

        ok = {"done": False, "liked": False}

        def on_resp(r):
            if r.request.method == "POST" and "addComment" in r.url:
                try:
                    txt = r.text()
                    print("[Qzone Comment]", r.status, txt[:200])
                    if '"ret":0' in txt:
                        ok["done"] = True
                except Exception:
                    pass
            elif r.request.method == "POST" and "internal_dolike_app" in r.url:
                try:
                    txt = r.text()
                    print("[Qzone Like]", r.status, txt[:200])
                    if '"ret":0' in txt:
                        ok["liked"] = True
                except Exception:
                    pass

        page.on("response", on_resp)
        page.goto(f"https://h5.qzone.qq.com/mqzone/profile?hostuin={target_uin}", wait_until="domcontentloaded", timeout=20000)
        time.sleep(3.5)

        # 评论前二次校验：若传入了 expect_sig，确认该条动态仍存在（防刚发又秒删误评旧动态）
        if expect_sig:
            cur_sig, _ = _extract_top_post(page)
            if not cur_sig or cur_sig != expect_sig:
                print(f"[Qzone 防误评拦截] 目标动态指纹已变化或已删除 (expect={expect_sig}, current={cur_sig})，跳过评论！")
                browser.close()
                return False

        if do_like:
            try:
                like_btn = page.locator('[data-hook="info-like"], .icon-like').first
                if like_btn.is_visible(timeout=2000):
                    cls = like_btn.get_attribute("class") or ""
                    txt = (like_btn.inner_text() or "").strip()
                    if "clicked" not in cls and "已赞" not in txt:
                        like_btn.tap()
                        time.sleep(1.2)
                    else:
                        ok["liked"] = True
            except Exception as e:
                print(f"[Qzone Like 异常] {e}")

        cmt = page.locator("text=评论").first
        cmt.click()
        time.sleep(1.0)
        ta = page.locator('textarea:visible, [contenteditable="true"]:visible').first
        ta.click()
        ta.fill(clean_text)
        time.sleep(0.5)
        send_btn = page.locator('button:has-text("发送"):visible, a:has-text("发送"):visible, button:has-text("发表"):visible, a:has-text("发表"):visible').first
        send_btn.click()
        time.sleep(3.5)
        browser.close()
        return ok["done"]


def like_friend(target_uin: str, expect_sig: str = "") -> bool:
    """只给指定好友主页最新一条说说点赞（不评论），启用移动端触屏模式避免点赞失效。"""
    pw_cookies = _get_qzone_cookies("h5.qzone.qq.com")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
        ctx = browser.new_context(
            viewport={"width": 412, "height": 915},
            has_touch=True,
            is_mobile=True,
            user_agent="Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/124.0.0.0 Mobile Safari/537.36",
        )
        ctx.add_cookies(pw_cookies)
        page = ctx.new_page()

        ok = {"liked": False}

        def on_resp(r):
            if r.request.method == "POST" and "internal_dolike_app" in r.url:
                try:
                    txt = r.text()
                    print("[Qzone Like]", r.status, txt[:200])
                    if '"ret":0' in txt:
                        ok["liked"] = True
                except Exception:
                    pass

        page.on("response", on_resp)
        page.goto(f"https://h5.qzone.qq.com/mqzone/profile?hostuin={target_uin}", wait_until="domcontentloaded", timeout=20000)
        time.sleep(3.5)

        if expect_sig:
            cur_sig, _ = _extract_top_post(page)
            if not cur_sig or cur_sig != expect_sig:
                print(f"[Qzone 防误赞拦截] 目标动态指纹已变化或已删除 (expect={expect_sig}, current={cur_sig})，跳过点赞！")
                browser.close()
                return False

        try:
            like_btn = page.locator('[data-hook="info-like"], .icon-like').first
            if like_btn.is_visible(timeout=2000):
                cls = like_btn.get_attribute("class") or ""
                txt = (like_btn.inner_text() or "").strip()
                if "clicked" not in cls and "已赞" not in txt:
                    like_btn.tap()
                    time.sleep(2.0)
                else:
                    ok["liked"] = True
        except Exception as e:
            print(f"[Qzone Like 异常] {e}")

        browser.close()
        return ok["liked"]


QZONE_DAILY_STATE = os.path.join(str(xc.ROOT / "data"), "qzone_daily_state.json")
QZONE_OWNER_WATCH_STATE = os.path.join(str(xc.ROOT / "data"), "qzone_owner_watch.json")
QZONE_REPLY_WATCH_STATE = os.path.join(str(xc.ROOT / "data"), "qzone_reply_watch.json")
QZONE_FRIENDS_WATCH_STATE = os.path.join(str(xc.ROOT / "data"), "qzone_friends_watch.json")


def _extract_feed_interactions(page, bot_uin: str = BOT_UIN) -> list[dict]:
    """扫描 H5 空间动态流，提取所有『别人评论了星辉的说说』或『别人在评论区回复了星辉』的互动事件。"""
    return page.evaluate("""(botUin) => {
        const parseParams = (s) => {
            const obj = {};
            if (!s) return obj;
            for (const part of s.split('&')) {
                const idx = part.indexOf('=');
                if (idx > 0) obj[part.slice(0, idx)] = decodeURIComponent(part.slice(idx + 1));
            }
            return obj;
        };
        const events = [];
        for (const feed of document.querySelectorAll('.feed.dataItem')) {
            const fParams = parseParams(feed.getAttribute('data-params') || '');
            const feedskey = fParams.feedskey || '';
            if (!feedskey) continue;
            const authorEl = feed.querySelector('.f-nick a, .username[data-hook="global-profile"]');
            const authorUin = authorEl ? (authorEl.getAttribute('data-params') || '') : '';
            const authorName = authorEl ? (authorEl.innerText || '').trim() : '';
            const rawText = (feed.innerText || '').trim();
            const postPreview = rawText.split(/\\n\\s*转发\\s+赞\\s+评论/)[0].slice(0, 180);
            const isOwnPost = (authorUin === botUin);
            const imgUrls = [];
            for (const im of feed.querySelectorAll('img')) {
                const s = im.getAttribute('data-src') || im.getAttribute('src') || '';
                if (s && !s.includes('qlogo') && !s.includes('qzonestyle')) imgUrls.push(s);
            }
            for (const bg of feed.querySelectorAll('[style*="background-image"], [data-bg], [data-img]')) {
                const st = bg.getAttribute('style') || '';
                const m = st.match(/url\\(["']?([^"')]+)["']?\\)/);
                const u = (m ? m[1] : '') || bg.getAttribute('data-bg') || bg.getAttribute('data-img') || '';
                if (u && !u.includes('qlogo') && !u.includes('qzonestyle')) imgUrls.push(u);
            }
            const uniqImgs = Array.from(new Set(imgUrls)).slice(0, 3);

            const items = feed.querySelectorAll('.min-comments .comment-item');
            for (const ci of items) {
                const cParams = parseParams(ci.getAttribute('data-params') || '');
                const cid = ci.getAttribute('data-commentid') || cParams.id || '';
                const cUin = cParams.uin || '';
                const cNick = cParams.nick || (ci.querySelector('.title .username')?.innerText || '').trim();
                const cTextEl = ci.querySelector('.comment-text');
                const cText = (cTextEl?.innerText || '').trim();
                const cAtMe = !!(cTextEl && (cTextEl.querySelector(`a[data-srctype="at"][data-params="${botUin}"]`) || cText.includes('@星辉')));

                // 情况 1：别人在星辉自己的说说下面发了一级评论，或在任意动态的一级评论里 @了星辉
                if (cUin && cUin !== botUin && cText && (isOwnPost || cAtMe)) {
                    events.push({
                        kind: cAtMe ? 'at_me_comment' : 'comment_on_own',
                        feedskey,
                        own_uin: authorUin,
                        cid,
                        comment_uin: cUin,
                        reply_idx: '',
                        author_name: authorName,
                        post_preview: postPreview,
                        img_urls: uniqImgs,
                        parent_text: '',
                        from_uin: cUin,
                        from_nick: cNick,
                        content: cText.slice(0, 200),
                    });
                }

                // 情况 2：二级回复列表中，有人回复了星辉、在星辉说说下留言、或在任意楼中楼里 @了星辉
                const replies = ci.querySelectorAll('.reply-list li.item');
                for (let idx = 0; idx < replies.length; idx++) {
                    const rl = replies[idx];
                    const rParams = parseParams(rl.getAttribute('data-params') || '');
                    const rUin = rParams.uin || '';
                    const targetUin = rParams.target_uin || '';
                    const rNick = rParams.nick || '';
                    const rFull = (rl.innerText || '').trim();
                    const colonIdx = rFull.indexOf(':');
                    const rContent = colonIdx >= 0 ? rFull.slice(colonIdx + 1).trim() : rFull;
                    const rAtMe = !!(rl.querySelector(`a[data-srctype="at"][data-params="${botUin}"]`) || rContent.includes('@星辉'));
                    if (rUin && rUin !== botUin && (targetUin === botUin || isOwnPost || rAtMe)) {
                        events.push({
                            kind: rAtMe ? 'at_me_reply' : (targetUin === botUin ? 'reply_to_me' : 'reply_on_own'),
                            feedskey,
                            own_uin: authorUin,
                            cid: cid || rParams.id,
                            comment_uin: cUin || botUin,
                            reply_idx: String(rParams.j ?? idx),
                            author_name: authorName,
                            post_preview: postPreview,
                            img_urls: uniqImgs,
                            parent_text: `${cNick}: ${cText}`.slice(0, 140),
                            from_uin: rUin,
                            from_nick: rNick,
                            content: rContent.slice(0, 200),
                        });
                    }
                }
            }
        }
        return events;
    }""", str(bot_uin))


def _decode_feedskey_to_srcid(feedskey: str) -> str:
    """将 H5 feedskey 解码为说说 srcId。"""
    fk = (feedskey or "").strip()
    parts = fk.split("_")
    tail = parts[-1] if parts else fk
    if len(tail) >= 32 and len(tail) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", tail):
        try:
            decoded = bytes.fromhex(tail).decode("ascii")
            if re.fullmatch(r"[0-9a-zA-Z_-]+", decoded):
                return decoded
        except Exception:
            pass
    return tail


def _calc_gtk(p_skey: str) -> int:
    h = 5381
    for ch in p_skey:
        h += (h << 5) + ord(ch)
    return h & 0x7FFFFFFF


def reply_feed_comment(
    feedskey: str,
    target_uin: str,
    text: str,
    comment_id: str = "",
    reply_idx: str = "",
    own_uin: str = "",
    comment_uin: str = "",
    target_nick: str = "",
) -> bool:
    """直连 H5 QQ 空间 addReply 接口精准回复楼中楼（自动修正腾讯前端 commentuin -4003 BUG）。"""
    clean_text = _sanitize_public_text(text)
    pw_cookies = _get_qzone_cookies("h5.qzone.qq.com")
    p_skey = next((c["value"] for c in pw_cookies if c["name"] == "p_skey"), "")
    g_tk = _calc_gtk(p_skey)
    src_id = _decode_feedskey_to_srcid(feedskey)
    host_uin = (own_uin or BOT_UIN).strip()
    root_cmt_uin = (comment_uin or target_uin or BOT_UIN).strip()
    cid = (comment_id or "1").strip()
    reply_content = (
        f"@{{uin:{target_uin},nick:{target_nick or '好友'}}} {clean_text}"
        if target_uin and str(target_uin) != str(root_cmt_uin)
        else clean_text
    )

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
        ctx = browser.new_context(
            viewport={"width": 412, "height": 915},
            user_agent="Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/124.0.0.0 Mobile Safari/537.36",
        )
        ctx.add_cookies(pw_cookies)
        page = ctx.new_page()

        tok = {"v": ""}

        def on_req(r):
            m = re.search(r"qzonetoken=([0-9a-fA-F]+)", r.url)
            if m and not tok["v"]:
                tok["v"] = m.group(1)

        page.on("request", on_req)
        page.goto(f"https://h5.qzone.qq.com/mqzone/profile?hostuin={host_uin}", wait_until="domcontentloaded", timeout=20000)
        time.sleep(3.2)
        if not tok["v"]:
            m = re.search(r'qzonetoken\s*=\s*["\']([0-9a-fA-F]+)["\']', page.content())
            if m:
                tok["v"] = m.group(1)

        mood_url = f"http://user.qzone.qq.com/{host_uin}/mood/{src_id}"
        s_uniq = f"{host_uin}_311_{src_id}"
        feed_meta = (
            f"&feedtype1=1&feedtype2=14&feedtype3=1&org_uniq_key="
            f"&sUniqId={s_uniq}&fExposUniqId=&colorexptid=0&colorstrategyid=0"
        )
        payload = {
            "appid": 311,
            "uin": int(BOT_UIN),
            "ownuin": str(host_uin),
            "commentuin": str(root_cmt_uin),
            "srcId": src_id,
            "commentid": str(cid),
            "content": reply_content,
            "busi_param": {
                "4": "",
                "5": mood_url,
                "6": mood_url,
                "16": "0",
                "23": "1",
                "30": "4",
                "48": "0",
                "52": "",
                "97": feed_meta,
                "101": f"0=&1=&2=&3=&4={host_uin}&5=&6=0&7=&8=&9=&10=0&76=",
                "104": "",
                "121": feed_meta,
                "141": "",
                "142": "5",
                "207": "0",
                "-100": f"appid:311+typeid:0+feedtype:2+hostuin:{BOT_UIN}+feedskey:{src_id}+",
            },
        }
        res = page.evaluate("""async ([token, gtk, body]) => {
            const url = "https://h5.qzone.qq.com/webapp/json/qzoneOperation/addReply?qzonetoken="
                + encodeURIComponent(token) + "&g_tk=" + gtk;
            const r = await fetch(url, {
                method: "POST",
                credentials: "include",
                headers: {"Content-Type": "application/json; charset=UTF-8"},
                body: JSON.stringify(body),
            });
            return {status: r.status, text: await r.text()};
        }""", [tok["v"], g_tk, payload])
        browser.close()
        txt = (res or {}).get("text") or ""
        print(f"[Qzone Reply] status={(res or {}).get('status')} resp={txt[:200]}")
        return (res or {}).get("status") == 200 and ('"ret":0' in txt or '"code":0' in txt)


def check_qzone_replies(bot_uin: str = BOT_UIN, is_qq_online: bool = False, force: bool = False) -> bool:
    """
    巡检 QQ 空间动态流：发现别人在星辉说说下留言，或在别人说说评论区回复了星辉时，
    走轻量 daily_routine 通道唤醒星辉去自然回复（0-Token 巡检，已回复/已见过的永不重复）。
    """
    if not is_qq_online and not force:
        return False
    now = datetime.datetime.now()
    if not force and not (8 <= now.hour <= 23):
        return False
    now_ts = time.time()

    state = {}
    if os.path.exists(QZONE_REPLY_WATCH_STATE):
        try:
            with open(QZONE_REPLY_WATCH_STATE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = {}

    if not force:
        next_ts = float(state.get("next_check_ts", 0.0))
        if next_ts > 0.0 and now_ts < next_ts:
            return False

    state["last_check_ts"] = round(now_ts, 1)
    state["next_check_ts"] = round(now_ts + random.uniform(15 * 60, 25 * 60), 1)
    seen = list(state.get("seen_keys") or [])
    seen_set = set(seen)
    os.makedirs(os.path.dirname(QZONE_REPLY_WATCH_STATE), exist_ok=True)
    with open(QZONE_REPLY_WATCH_STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    try:
        pw_cookies = _get_qzone_cookies("h5.qzone.qq.com")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
            ctx = browser.new_context(
                viewport={"width": 412, "height": 915},
                user_agent="Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/124.0.0.0 Mobile Safari/537.36",
            )
            ctx.add_cookies(pw_cookies)
            page = ctx.new_page()
            page.goto("https://h5.qzone.qq.com/mqzone/index", wait_until="domcontentloaded", timeout=20000)
            time.sleep(3.5)
            events = _extract_feed_interactions(page, bot_uin=bot_uin)
            browser.close()

        import hashlib
        new_events = []
        for ev in events:
            raw_k = f"{ev['feedskey']}|{ev['cid']}|{ev['reply_idx']}|{ev['from_uin']}|{ev['content'][:40]}"
            ek = hashlib.sha1(raw_k.encode("utf-8", errors="ignore")).hexdigest()[:16]
            if ek not in seen_set:
                seen_set.add(ek)
                seen.append(ek)
                new_events.append(ev)

        # 只保留最近 200 条指纹防文件膨胀
        state["seen_keys"] = seen[-200:]
        with open(QZONE_REPLY_WATCH_STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)

        if not new_events:
            return False

        from brain_wakeup import wake_xinghui
        # 单次最多合并提醒最近 3 条新互动，省额度
        picked = new_events[:3]
        lines = []
        for idx, ev in enumerate(picked, 1):
            who = f"{ev['from_nick'] or '好友'} (QQ:{ev['from_uin']})"
            kind_txt = (
                "在评论区 @了你" if ev["kind"] in ("at_me_comment", "at_me_reply")
                else ("在评论区回复了你" if ev["kind"] == "reply_to_me" else "评论了你的说说")
            )
            local_imgs = _download_qzone_images(ev.get("img_urls") or [], f"reply_{int(now_ts)}_{idx}", max_count=2)
            img_note = (
                "   - 原动态配图（回复前请先用 read_file 看完图再接话，别盲猜！）:\n"
                + "\n".join(f"     * {p}" for p in local_imgs)
                + "\n"
                if local_imgs else ""
            )
            cmd = (
                f'python "{xc.CODE}/qzone_social.py" reply '
                f'"{ev["feedskey"]}" "{ev["from_uin"]}" "你的回复内容" '
                f'--cid "{ev["cid"]}" --own-uin "{ev.get("own_uin", "")}" '
                f'--comment-uin "{ev.get("comment_uin", "")}" --nick "{ev.get("from_nick", "")}"'
            )
            lines.append(
                f"{idx}. 【{who} {kind_txt}】\n"
                f"   - 原动态({ev['author_name']}): {ev['post_preview']}\n"
                + img_note
                + (f"   - 上一条评论: {ev['parent_text']}\n" if ev["parent_text"] else "")
                + f"   - 对方说: {ev['content']}\n"
                f"   - 回复命令: `{cmd}`"
            )
        prompt = (
            "【QQ空间新评论/回复提醒】\n"
            "刷空间发现有人在评论区找你搭话啦！请用自然灵动、像真人好朋友互怼/聊天的简短口语回复对方（觉得没必要回也可以略过）：\n\n"
            + "\n\n".join(lines)
            + "\n\n【严格红线】空间评论区是公开场合，绝对严禁称呼「主人」，严禁提任何系统/硬件/后台词，全程纯文字干脆收尾。"
        )
        ok, _ = wake_xinghui(prompt, route_key="daily_routine", title_hint="星辉日常")
        return ok
    except Exception as exc:
        print(f"[空间评论巡检异常] {exc}")
        return False


def check_owner_qzone_updates(owner_uin: str = str(xc.config().get("owner_qq") or 0), is_qq_online: bool = False) -> bool:
    """
    双向逛 QQ 空间：每 30 分钟轻量巡检一次主人主页最新说说（08:00~23:30）。
    - 首次运行仅静默记录当前最新动态指纹，不挖坟评论旧动态；
    - 检测到主人发了全新说说后，唤醒星辉自然点赞并留一句真情实感的评论（严禁叫主人）。
    """
    if not is_qq_online:
        return False
    now = datetime.datetime.now()
    if not (8 <= now.hour <= 23):
        return False
    now_ts = time.time()

    state = {}
    if os.path.exists(QZONE_OWNER_WATCH_STATE):
        try:
            with open(QZONE_OWNER_WATCH_STATE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = {}

    next_check_ts = float(state.get("next_check_ts", 0.0))
    if next_check_ts > 0.0:
        if now_ts < next_check_ts:
            return False
    elif now_ts - float(state.get("last_check_ts", 0.0)) < 1500.0:
        return False

    # 25~45 分钟随机抖动间隔，更像真人随手刷空间并降低风控概率
    jitter_sec = random.uniform(25 * 60, 45 * 60)
    state["last_check_ts"] = round(now_ts, 1)
    state["next_check_ts"] = round(now_ts + jitter_sec, 1)
    os.makedirs(os.path.dirname(QZONE_OWNER_WATCH_STATE), exist_ok=True)
    with open(QZONE_OWNER_WATCH_STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    try:
        pw_cookies = _get_qzone_cookies("h5.qzone.qq.com")
        latest_text = ""
        latest_sig = ""
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
            ctx = browser.new_context(
                viewport={"width": 412, "height": 915},
                user_agent="Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/124.0.0.0 Mobile Safari/537.36",
            )
            ctx.add_cookies(pw_cookies)
            page = ctx.new_page()
            page.goto(f"https://h5.qzone.qq.com/mqzone/profile?hostuin={owner_uin}", wait_until="domcontentloaded", timeout=20000)
            time.sleep(3.5)
            latest_sig, latest_text, latest_img_urls = _extract_top_post_with_images(page)
            browser.close()

        if not latest_sig:
            return False

        prev_sig = state.get("last_seen_sig", "")
        state["last_seen_sig"] = latest_sig
        state["last_seen_preview"] = latest_text[:120]
        with open(QZONE_OWNER_WATCH_STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)

        # 首次建档、指纹未变、或评论区里已经有星辉自己的留言 -> 绝不重复评论
        if not prev_sig or prev_sig == latest_sig or "\n星辉:" in latest_text or "\n星辉：" in latest_text:
            return False

        local_imgs = _download_qzone_images(latest_img_urls, f"owner_{latest_sig}", max_count=2)
        img_block = (
            "- 动态配图（评论前请务必先用 read_file 看完图再评论，绝不盲猜！）:\n"
            + "\n".join(f"  * {p}" for p in local_imgs)
            + "\n"
            if local_imgs else ""
        )

        from brain_wakeup import wake_xinghui
        prompt = (
            f"【QQ空间双向互动 · 刷到 Owner 发新动态啦】\n"
            f"- 好友 QQ: {owner_uin}\n"
            f"- 最新动态内容摘录:\n{latest_text}\n"
            f"{img_block}\n"
            f"指令说明：你刷空间刚好看到 Owner 刚发了这条新动态！请先看完配图（如有）再用自然贴心、像真实好朋友一样的口吻，给他点个赞并留一句简短真情实感的评论。\n"
            f"【严格红线】空间评论区是公开场合，绝对严禁称呼「主人」，严禁提任何系统/硬件/后台词，全程纯文字干脆收尾。\n"
            f"直接运行：`python \"{xc.CODE}/qzone_social.py\" comment {owner_uin} \"你的评论内容\" --like --expect-sig {latest_sig}`"
        )
        ok, _ = wake_xinghui(prompt, route_key="daily_routine", title_hint="星辉日常")
        return ok
    except Exception:
        return False


def _extract_friend_feeds(page, bot_uin: str = BOT_UIN, skip_uins: set[str] | None = None) -> list[dict]:
    """扫描 H5 空间好友动态流，提取好友发布的新说说（跳过自己和指定跳过列表）。"""
    skip_list = list(skip_uins or set())
    return page.evaluate("""([botUin, skipList]) => {
        const parseParams = (s) => {
            const obj = {};
            if (!s) return obj;
            for (const part of s.split('&')) {
                const idx = part.indexOf('=');
                if (idx > 0) obj[part.slice(0, idx)] = decodeURIComponent(part.slice(idx + 1));
            }
            return obj;
        };
        const skipSet = new Set(skipList);
        skipSet.add(botUin);
        const out = [];
        for (const feed of document.querySelectorAll('.feed.dataItem')) {
            const fParams = parseParams(feed.getAttribute('data-params') || '');
            const feedskey = fParams.feedskey || '';
            if (!feedskey) continue;
            const authorEl = feed.querySelector('.f-nick a, .username[data-hook="global-profile"]');
            const authorUin = authorEl ? (authorEl.getAttribute('data-params') || '').trim() : '';
            const authorName = authorEl ? (authorEl.innerText || '').trim() : '';
            if (!authorUin || skipSet.has(authorUin)) continue;

            const rawText = (feed.innerText || '').trim();
            const headLines = rawText.split('\\n').map(x => x.trim()).filter(Boolean).slice(0, 4);
            const timeLine = headLines.find(l => /刚刚|分钟前|小时前|今天|昨天|前天|\\d+月\\d+日|\\d{1,2}:\\d{2}/.test(l)) || '';
            const postPreview = rawText.split(/\\n\\s*(?:转发\\s+赞\\s+评论|赞\\s+评论)/)[0].slice(0, 320);

            const likeBtn = feed.querySelector('[data-hook="info-like"], .icon-like');
            const likeCls = likeBtn ? (likeBtn.getAttribute('class') || '') : '';
            const likeTxt = likeBtn ? (likeBtn.innerText || '').trim() : '';
            const alreadyLiked = likeCls.includes('clicked') || likeTxt.includes('已赞') || rawText.includes('我和') && rawText.includes('觉得很赞');
            const alreadyCommented = rawText.includes('\\n星辉:') || rawText.includes('\\n星辉：');

            const imgUrls = [];
            for (const im of feed.querySelectorAll('img')) {
                const s = im.getAttribute('data-src') || im.getAttribute('src') || '';
                if (s && !s.includes('qlogo') && !s.includes('qzonestyle') && !s.includes('face/')) imgUrls.push(s);
            }
            for (const bg of feed.querySelectorAll('[style*="background-image"], [data-bg], [data-img]')) {
                const st = bg.getAttribute('style') || '';
                const m = st.match(/url\\(["']?([^"')]+)["']?\\)/);
                const u = (m ? m[1] : '') || bg.getAttribute('data-bg') || bg.getAttribute('data-img') || '';
                if (u && !u.includes('qlogo') && !u.includes('qzonestyle') && !u.includes('face/')) imgUrls.push(u);
            }
            out.push({
                feedskey,
                author_uin: authorUin,
                author_name: authorName,
                time_line: timeLine,
                post_preview: postPreview,
                img_urls: Array.from(new Set(imgUrls)).slice(0, 3),
                already_liked: alreadyLiked,
                already_commented: alreadyCommented,
            });
        }
        return out;
    }""", [bot_uin, skip_list])


def _is_fresh_friend_post(time_line: str) -> bool:
    """仅互动近期（今天内）的好友动态，避免挖坟评昨天/前天/往日旧说说。"""
    t = (time_line or "").strip()
    if not t:
        return True
    if any(old in t for old in ("昨天", "前天", "年")):
        return False
    if re.search(r"\d+月\d+日", t):
        return False
    return True


def check_friends_qzone_updates(
    bot_uin: str = BOT_UIN,
    owner_uin: str = str(xc.config().get("owner_qq") or 0),
    is_qq_online: bool = False,
    force: bool = False,
) -> bool:
    """
    好友空间串门巡检（08:00~23:30，每 40~70 分钟随机刷一次好友动态流）：
    - 首次运行仅静默建档当前页 feedskey，绝不挖坟旧动态；
    - 跳过星辉自己与主人（主人由 check_owner_qzone_updates 专属巡检）；
    - 每天最多互动 6 条，每次巡检最多挑 1 条最新好友动态唤醒星辉自由决定点赞、点赞+评论或略过。
    """
    if not is_qq_online:
        return False
    now = datetime.datetime.now()
    if not force and not (8 <= now.hour <= 23):
        return False
    now_ts = time.time()
    today_str = now.strftime("%Y-%m-%d")

    state = {}
    if os.path.exists(QZONE_FRIENDS_WATCH_STATE):
        try:
            with open(QZONE_FRIENDS_WATCH_STATE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = {}

    if state.get("today") != today_str:
        state["today"] = today_str
        state["daily_count"] = 0

    if not force:
        next_check_ts = float(state.get("next_check_ts", 0.0))
        if next_check_ts > 0.0 and now_ts < next_check_ts:
            return False
        if int(state.get("daily_count", 0)) >= 4:
            return False

    jitter_sec = random.uniform(60 * 60, 90 * 60)
    state["last_check_ts"] = round(now_ts, 1)
    state["next_check_ts"] = round(now_ts + jitter_sec, 1)
    os.makedirs(os.path.dirname(QZONE_FRIENDS_WATCH_STATE), exist_ok=True)
    with open(QZONE_FRIENDS_WATCH_STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    try:
        pw_cookies = _get_qzone_cookies("h5.qzone.qq.com")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
            ctx = browser.new_context(
                viewport={"width": 412, "height": 915},
                has_touch=True,
                is_mobile=True,
                user_agent="Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/124.0.0.0 Mobile Safari/537.36",
            )
            ctx.add_cookies(pw_cookies)
            page = ctx.new_page()
            page.goto("https://h5.qzone.qq.com/mqzone/index", wait_until="domcontentloaded", timeout=20000)
            time.sleep(4.0)
            feeds = _extract_friend_feeds(page, bot_uin=bot_uin, skip_uins={owner_uin})
            browser.close()

        seen_keys = list(state.get("seen_keys", []))
        seen_set = set(seen_keys)

        # 首次建档：静默记下当前动态流中的所有 feedskey，不挖坟
        if not state.get("initialized"):
            for fd in feeds:
                k = fd.get("feedskey", "")
                if k and k not in seen_set:
                    seen_keys.append(k)
                    seen_set.add(k)
            state["initialized"] = True
            state["seen_keys"] = seen_keys[-120:]
            with open(QZONE_FRIENDS_WATCH_STATE, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
            return False

        picked = None
        for fd in feeds:
            k = fd.get("feedskey", "")
            if not k or k in seen_set:
                continue
            seen_keys.append(k)
            seen_set.add(k)
            if fd.get("already_liked") or fd.get("already_commented"):
                continue
            if not _is_fresh_friend_post(fd.get("time_line", "")):
                continue
            if picked is None:
                picked = fd

        state["seen_keys"] = seen_keys[-120:]
        if not picked:
            with open(QZONE_FRIENDS_WATCH_STATE, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
            return False

        state["daily_count"] = int(state.get("daily_count", 0)) + 1
        state["last_interacted"] = {
            "author_uin": picked["author_uin"],
            "author_name": picked["author_name"],
            "feedskey": picked["feedskey"],
            "preview": picked["post_preview"][:80],
            "at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with open(QZONE_FRIENDS_WATCH_STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)

        sig_short = hashlib.md5(picked["feedskey"].encode("utf-8")).hexdigest()[:10]
        local_imgs = _download_qzone_images(picked.get("img_urls", []), f"friend_{sig_short}", max_count=2)
        img_block = (
            "- 动态配图（评论前请务必先用 read_file 看完图再决定怎么评，绝不盲猜！）:\n"
            + "\n".join(f"  * {p}" for p in local_imgs)
            + "\n"
            if local_imgs else ""
        )

        from brain_wakeup import wake_xinghui
        prompt = (
            f"【QQ空间好友串门 · 刷到好友发新动态啦】\n"
            f"- 好友: {picked['author_name']} (QQ: {picked['author_uin']})\n"
            f"- 动态时间: {picked.get('time_line') or '刚刚'}\n"
            f"- 动态内容摘录:\n{picked['post_preview']}\n"
            f"{img_block}\n"
            f"指令说明：你随手刷 QQ 空间看到好友刚发了这条新动态！请像真实好朋友一样自然判断怎么互动：\n"
            f"1. 如果内容有意思、能自然搭上话：先看完配图（如有），点赞并留一句简短真实、不端着不尬夸的短评：\n"
            f"   `python \"{xc.CODE}/qzone_social.py\" comment {picked['author_uin']} \"你的评论内容\" --like`\n"
            f"2. 如果没啥好硬凑的评论，但顺手支持一下不错：直接默默点个赞即可：\n"
            f"   `python \"{xc.CODE}/qzone_social.py\" like {picked['author_uin']}`\n"
            f"3. 如果是广告、抽奖转发或实在无感的内容：直接略过静默，不要硬互动。\n"
            f"【严格红线】空间是公开场合，绝对严禁称呼「主人」，严禁提任何系统/硬件/后台词，句尾干脆不带波浪号。"
        )
        ok, _ = wake_xinghui(prompt, route_key="daily_routine", title_hint="星辉日常")
        return ok
    except Exception:
        return False


def _fetch_own_latest_text(uin: str | None = None) -> str:
    """用手机版 h5 页读自己空间最新一条说说正文，用于发完后的验收。"""
    try:
        if uin is None:
            req = urllib.request.Request(
                xc.onebot_url() + "/get_login_info",
                data=b"{}",
                headers={"Content-Type": "application/json"},
            )
            with _DIRECT_OPENER.open(req, timeout=6) as resp:
                uin = str(json.loads(resp.read().decode("utf-8"))["data"]["user_id"])
        cookies = _get_qzone_cookies()
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-proxy-server"])
            ctx = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
                ),
                viewport={"width": 420, "height": 900},
                is_mobile=True,
                has_touch=True,
            )
            ctx.add_cookies(cookies)
            page = ctx.new_page()
            page.goto(f"https://h5.qzone.qq.com/mqzone/profile?hostuin={uin}",
                      wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(6000)
            body = page.evaluate("() => document.body.innerText || ''")
            browser.close()
        # 第一段超过 20 字、且不是导航词的内容，基本就是最新说说的开头
        lines = [ln.strip() for ln in body.splitlines() if len(ln.strip()) >= 20]
        for ln in lines:
            if any(k in ln for k in ("照片", "日志", "留言", "访客", "礼物", "最近联系人")):
                continue
            return ln[:80]
        return ""
    except Exception as err:
        print(f"[空间验收] 读取失败: {err}")
        return ""


def maybe_trigger_daily_qzone(is_qq_online: bool = False) -> bool:
    """每日在 14:30~21:30 之间随机挑一个自然时间点，唤醒星辉发一条今日 QQ 空间日常（每天至多 1 次）。"""
    if not is_qq_online:
        return False
    now = datetime.datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    state = {}
    if os.path.exists(QZONE_DAILY_STATE):
        try:
            with open(QZONE_DAILY_STATE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = {}

    if state.get("last_posted_date") == today_str:
        return False

    if state.get("plan_date") != today_str:
        # 每天随机挑选 14:30 ~ 21:30 之间的某分钟作为今天的发圈时刻
        target_min_of_day = random.randint(14 * 60 + 30, 21 * 60 + 30)
        state["plan_date"] = today_str
        state["target_hour"] = target_min_of_day // 60
        state["target_minute"] = target_min_of_day % 60
        os.makedirs(os.path.dirname(QZONE_DAILY_STATE), exist_ok=True)
        with open(QZONE_DAILY_STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        return False

    cur_min = now.hour * 60 + now.minute
    tgt_min = int(state.get("target_hour", 16)) * 60 + int(state.get("target_minute", 0))
    if cur_min < tgt_min:
        return False

    # 若上次唤醒失败过，冷却 10 分钟后再试，避免高频重试
    last_attempt_ts = float(state.get("last_attempt_ts") or 0.0)
    if time.time() - last_attempt_ts < 600:
        return False

    # 先落盘锁定今日日期，防止重复触发
    state["last_posted_date"] = today_str
    state["last_attempt_ts"] = time.time()
    with open(QZONE_DAILY_STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    try:
        from brain_wakeup import wake_xinghui
        life_snapshot = ""
        try:
            import life_rhythm
            st = life_rhythm.get_life_state(now=now)
            notes = (st.get("mood_notes") or [])[-4:]
            worries = [(w.get("text") if isinstance(w, dict) else str(w)) for w in (st.get("worries") or [])[-2:]]
            echo = st.get("overnight_echo") or ""
            weather_desc = (st.get("weather_cache") or {}).get("desc") or ""
            life_snapshot = (
                f"\n【今天星辉的真实状态与经历参考】当前心情 {st.get('mood')}/100（{st.get('mood_label')}）"
                + (f" | 当地天气：{weather_desc}" if weather_desc else "")
                + (f" | 睡醒回响：{echo}" if echo else "")
                + (f" | 今日经历/情绪片段：{'；'.join(notes)}" if notes else "")
                + (f" | 最近惦记的小心事：{'；'.join(worries)}" if worries else "")
                + "\n"
            )
        except Exception:
            pass
        _ref_rule = "仅使用自己确认有权使用的本地配图。没有配图就保留纯文字。"
        prompt = (
            "【每日 QQ 空间自动营业时间到】\n"
            f"现在是 {now.strftime('%Y-%m-%d %H:%M')}，今天你还没发过 QQ 空间动态呢！\n"
            "【内容创作原则（绝对活人感，严禁人机味！）】\n"
            "1. 像真实少女随手发朋友圈/QQ空间一样，一两句自然大白话短句就行（20~60字最佳），松弛、口语、带点小吐槽或碎碎念。\n"
            "2. 严禁每次开头报天气（如「阴天9度」「多云10度」这种天气预报开场白绝对禁止！）；严禁把后台情绪标签原样拼进句子里（如「认真解释」「无奈摊手」「前排吃瓜」这种机械词）；严禁结尾写小学作文式鸡汤升华（如「果然快乐就是这么简单」「今天也是心情美滋滋的一天」「什么烦恼都没了」）。\n"
            "3. 优先写今天真正觉得好玩的小事、突然冒出来的念头、或者随口吐槽（群友或私聊隐私自然脱敏）。\n"
            f"{life_snapshot}"
            f"{_ref_rule}"
            "【严格红线】绝对禁止在空间动态和评论区称呼「主人」，绝对禁止泄露 Owner 的任何隐私或硬件/系统参数！"
        )
        ok, _ = wake_xinghui(prompt, route_key="daily_routine", title_hint="星辉日常")
        # 仅在唤醒投递本身失败时才解锁（画图+发空间为异步过程需 1~3 分钟，严禁短时间同步验收误解锁）
        if not ok:
            state.pop("last_posted_date", None)
            with open(QZONE_DAILY_STATE, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
            print("[空间触发] wake_xinghui 投递失败，已解锁并冷却 10 分钟后重试")
            return False
        return True
    except Exception:
        state.pop("last_posted_date", None)
        try:
            with open(QZONE_DAILY_STATE, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        return False


def main():
    parser = argparse.ArgumentParser(description="星辉 QQ 空间（朋友圈）发动态与好友互动工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_post = sub.add_parser("post", help="发一条 QQ 空间说说")
    p_post.add_argument("text", help="动态文字内容")
    p_post.add_argument("--image", default=None, help="可选附图绝对路径")

    p_cmt = sub.add_parser("comment", help="去好友空间最新说说评论/点赞")
    p_cmt.add_argument("uin", help="好友 QQ 号")
    p_cmt.add_argument("text", help="评论内容")
    p_cmt.add_argument("--like", action="store_true", help="顺便点赞")
    p_cmt.add_argument("--expect-sig", default="", help="评论前二次校验的目标动态指纹（防秒删误评旧动态）")

    p_like = sub.add_parser("like", help="只给好友空间最新说说点赞（不评论）")
    p_like.add_argument("uin", help="好友 QQ 号")
    p_like.add_argument("--expect-sig", default="", help="点赞前二次校验的目标动态指纹")

    p_rep = sub.add_parser("reply", help="回复空间动态下的某条评论或楼中楼回复")
    p_rep.add_argument("feedskey", help="目标动态的 feedskey")
    p_rep.add_argument("target_uin", help="被回复者的 QQ 号")
    p_rep.add_argument("text", help="回复内容")
    p_rep.add_argument("--cid", default="", help="评论 ID")
    p_rep.add_argument("--reply-idx", default="", help="二级回复序号 j")
    p_rep.add_argument("--own-uin", default="", help="动态作者 QQ 号")
    p_rep.add_argument("--comment-uin", default="", help="一级评论楼主 QQ 号")
    p_rep.add_argument("--nick", default="", help="被回复者昵称")

    p_chk = sub.add_parser("check-replies", help="立即巡检一次空间新评论/回复")
    p_chk_f = sub.add_parser("check-friends", help="立即巡检一次好友空间新动态")

    args = parser.parse_args()
    if args.cmd == "post":
        ok = post_shuoshuo(args.text, image_path=args.image)
        print("POST_SUCCESS" if ok else "POST_FINISHED_CHECK_SCREENSHOT")
    elif args.cmd == "comment":
        ok = comment_friend(args.uin, args.text, do_like=args.like, expect_sig=args.expect_sig)
        print("COMMENT_SUCCESS" if ok else "COMMENT_SKIPPED_OR_FINISHED")
    elif args.cmd == "like":
        ok = like_friend(args.uin, expect_sig=args.expect_sig)
        print("LIKE_SUCCESS" if ok else "LIKE_FAILED_OR_SKIPPED")
    elif args.cmd == "reply":
        ok = reply_feed_comment(
            args.feedskey, args.target_uin, args.text,
            comment_id=args.cid, reply_idx=args.reply_idx,
            own_uin=args.own_uin, comment_uin=args.comment_uin,
            target_nick=args.nick,
        )
        print("REPLY_SUCCESS" if ok else "REPLY_FAILED_OR_SKIPPED")
    elif args.cmd == "check-replies":
        ok = check_qzone_replies(is_qq_online=True, force=True)
        print("REPLIES_TRIGGERED" if ok else "NO_NEW_REPLIES")
    elif args.cmd == "check-friends":
        ok = check_friends_qzone_updates(is_qq_online=True, force=True)
        print("FRIENDS_TRIGGERED" if ok else "NO_NEW_FRIEND_FEEDS")


if __name__ == "__main__":
    main()
