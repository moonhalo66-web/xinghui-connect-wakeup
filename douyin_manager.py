"""可选抖音私信服务。只允许已配置的联系人，使用独立浏览器目录。"""
from __future__ import annotations

import xh_config as xc

from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import queue
import random
import re
import sys
import threading
import time

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from brain_wakeup import check_domestic_net, load_brain_config, wake_xinghui


DATA_DIR = str(xc.DATA)
PROFILE_DIR = os.path.join(DATA_DIR, "douyin_profile")
QR_SAVE_PATH = str(xc.ROOT / "data/douyin_live_qr.png")

cmd_queue: queue.Queue[dict] = queue.Queue()
shared_state = {
    "logged_in": False,
    "captcha_required": False,
    "chat_open": False,
    "last_incoming": "",
    "qr_ready": False,
    "edge_ua": "",
}
sent_by_xinghui: deque[str] = deque(maxlen=100)
initial_seeded: bool = False
last_forwarded_msg: str | None = None
handled_fans_msgs: dict[str, str] = {}
fans_cooldown: dict[str, float] = {}
fans_daily_count: dict[str, dict[str, int]] = {}
last_fan_scan_ts: float = 0.0
last_fan_wakeup_ts: float = 0.0
fans_seeded: bool = False
current_active_session: str = "Owner"
last_active_time: float = time.time()

# 粉丝/陌生人私信低频防打扰与防风控阈值（Owner 主人通道保持 4s 零冷却最高优先级）
FAN_SCAN_INTERVAL = 180.0     # 每 3 分钟最多巡检一次非主人会话列表
FAN_GLOBAL_COOLDOWN = 180.0   # 全局两次粉丝唤醒之间至少间隔 3 分钟
FAN_USER_COOLDOWN = 1200.0    # 同一位粉丝/陌生人冷却 20 分钟
FAN_DAILY_MAX = 5             # 同一位粉丝单日最多自动唤醒回复 5 次


def detect_edge_ua() -> str:
    """动态检测本机安装的最新 Edge 主版本号，杜绝 UA 与 sec-ch-ua 版本不一致触发抖音掉线！"""
    found_majors: list[int] = []
    for base in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application",
        r"C:\Program Files\Microsoft\Edge\Application",
    ):
        if os.path.isdir(base):
            for name in os.listdir(base):
                m = re.match(r"^(\d+)\.\d+\.\d+\.\d+$", name)
                if m:
                    found_majors.append(int(m.group(1)))
    major = str(max(found_majors)) if found_majors else "156"
    return (
        f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36 Edg/{major}.0.0.0"
    )


class NerveHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _reply_json(self, code: int, data: dict):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/status":
            self._reply_json(200, {"ok": True, **shared_state})
        else:
            self._reply_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
        try:
            body = json.loads(raw)
        except Exception:
            body = {}

        ev = threading.Event()
        holder: dict = {}

        if self.path == "/send":
            cfg = xc.config()
            if not cfg.get("enable_douyin") or not body.get("target") or body.get("target") != cfg.get("owner_douyin_name"):
                self._reply_json(403, {"ok": False})
                return
            cmd_queue.put({
                "action": "send",
                "target": body.get("target") or "Owner",
                "text": (body.get("text") or "").strip(),
                "event": ev,
                "holder": holder,
            })
            ev.wait(timeout=30)
            res = holder.get("result") or {"ok": False, "error": "timeout"}
            self._reply_json(200 if res.get("ok") else 500, res)
        elif self.path == "/open_qr":
            cmd_queue.put({
                "action": "open_qr",
                "event": ev,
                "holder": holder,
            })
            ev.wait(timeout=20)
            res = holder.get("result") or {"ok": False, "error": "timeout"}
            self._reply_json(200 if res.get("ok") else 500, res)
        elif self.path == "/inspect":
            cmd_queue.put({
                "action": "inspect",
                "event": ev,
                "holder": holder,
            })
            ev.wait(timeout=25)
            res = holder.get("result") or {"ok": False, "error": "timeout"}
            self._reply_json(200 if res.get("ok") else 500, res)
        elif self.path == "/follow_owner":
            cmd_queue.put({
                "action": "follow_owner",
                "event": ev,
                "holder": holder,
            })
            ev.wait(timeout=35)
            res = holder.get("result") or {"ok": False, "error": "timeout"}
            self._reply_json(200 if res.get("ok") else 500, res)
        elif self.path == "/reload_and_check":
            cmd_queue.put({
                "action": "reload_and_check",
                "event": ev,
                "holder": holder,
            })
            ev.wait(timeout=35)
            res = holder.get("result") or {"ok": False, "error": "timeout"}
            self._reply_json(200 if res.get("ok") else 500, res)
        elif self.path == "/search_read":
            timeout_sec = int(body.get("timeout") or 55)
            cmd_queue.put({
                "action": "search_read",
                "query": (body.get("query") or "").strip(),
                "event": ev,
                "holder": holder,
            })
            ev.wait(timeout=timeout_sec)
            res = holder.get("result") or {"ok": False, "error": "timeout"}
            self._reply_json(200 if res.get("ok") else 500, res)
        else:
            self._reply_json(404, {"ok": False, "error": "not_found"})


def is_really_logged_in(page) -> bool:
    """诚实检测抖音登录态与滑块验证弹窗：绝不谎报！"""
    try:
        cap_loc = page.locator('text="请完成下列验证后继续"')
        if cap_loc.count() > 0 and cap_loc.first.is_visible():
            shared_state["captcha_required"] = True
            return False
        shared_state["captcha_required"] = False

        login_btns = page.get_by_role("button", name="登录")
        if login_btns.count() > 0 and login_btns.first.is_visible():
            return False
        for modal_txt in ("扫码登录", "登录后免费畅享高清视频", "身份验证"):
            loc = page.locator(f'text="{modal_txt}"')
            if loc.count() > 0 and loc.first.is_visible():
                return False
        has_header_avatar = page.evaluate("""() => {
            const selfLink = document.querySelector('a[href*="/user/self"]');
            if (selfLink) return true;
            const imgs = Array.from(document.querySelectorAll('header img, #douyin-header img'));
            return imgs.some(img => {
                const src = img.src || '';
                const r = img.getBoundingClientRect();
                return r.top >= 0 && r.top < 85 && r.left > 1150 && r.width >= 26 && (src.includes('aweme') || src.includes('douyinpic') || src.includes('byteimg'));
            });
        }""")
        if has_header_avatar:
            return True
        if page.locator('text="Owner"').or_(page.locator('text="Owner"')).count() > 0:
            return True
        return False
    except Exception:
        return False


def get_current_chat_title(page) -> str:
    """获取当前右侧私信面板顶部显示的真实聊天对象名称（仅在进入单人会话层时非空）"""
    try:
        title = page.evaluate("""() => {
            const el = document.querySelector('.StackLayoutStackChatHeadertitle');
            if (el && el.getBoundingClientRect().width > 0) {
                return (el.innerText || '').replace(/\\s+/g, ' ').trim();
            }
            return '';
        }""")
        return title or ""
    except Exception:
        return ""


def ensure_drawer_open(page):
    """确保右侧消息抽屉面板已展开，并退出任何残留搜索态。"""
    try:
        opened = page.evaluate("""() => {
            const panel = document.querySelector('.StackLayoutpageslayerContent');
            if (panel && panel.getBoundingClientRect().width > 0) {
                const cancel = document.querySelector('.searchSearchInputsearch_cancel');
                if (cancel && cancel.getBoundingClientRect().width > 0) cancel.click();
                return true;
            }
            const msgP = Array.from(document.querySelectorAll('*')).find(el => el.children.length === 0 && (el.innerText || '').trim() === '消息');
            if (msgP) {
                const btn = msgP.closest('div') || msgP;
                btn.click();
                return false;
            }
            return false;
        }""")
        if not opened:
            page.wait_for_timeout(1200)
            page.evaluate("""() => {
                const cancel = document.querySelector('.searchSearchInputsearch_cancel');
                if (cancel && cancel.getBoundingClientRect().width > 0) cancel.click();
            }""")
        return True
    except Exception as exc:
        print(f"[展开抽屉异常] {exc}")
    return False


def switch_to_session(page, target_name: str) -> bool:
    """精准切换右侧 StackLayout 私信面板至指定联系人（支持 Owner 及任意粉丝/陌生人）。"""
    global current_active_session, last_active_time
    clean_target = (target_name or "Owner").replace('\xa0', ' ').strip()

    ensure_drawer_open(page)

    def _title_matches(t: str) -> bool:
        if not t:
            return False
        tl = t.lower()
        cl = clean_target.lower()
        return cl == tl

    # 1. 检查当前是否已经在目标会话页且输入框可用
    curr_title = get_current_chat_title(page).replace('\xa0', ' ').strip()
    has_editor = page.evaluate("""() => {
        const panel = document.querySelector('.componentsRightPanelwrapper');
        if (!panel || panel.getBoundingClientRect().width === 0) return false;
        return !!panel.querySelector('.zone-container.editor-kit-container, [contenteditable="true"]');
    }""")
    if _title_matches(curr_title) and has_editor:
        current_active_session = curr_title
        last_active_time = time.time()
        return True

    # 2. 若当前处于其他人的聊天子页，先点击左上角返回箭头退回会话列表页
    if curr_title and not _title_matches(curr_title):
        page.evaluate("""() => {
            const backEl = document.querySelector('.StackLayoutStackTitleBarleftArea svg') || document.querySelector('.StackLayoutStackTitleBarleftArea');
            if (backEl) {
                const r = backEl.getBoundingClientRect();
                const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                for (const evType of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
                    const Cls = evType.startsWith('pointer') ? PointerEvent : MouseEvent;
                    backEl.dispatchEvent(new Cls(evType, { bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy, button: 0, buttons: 1 }));
                }
            }
        }""")
        page.wait_for_timeout(700)

    # 3. 在列表页找到目标联系人的标题并派发完整指针事件链压栈进入聊天页
    try:
        clicked = page.evaluate("""(target) => {
            const cancel = document.querySelector('.searchSearchInputsearch_cancel');
            if (cancel && cancel.getBoundingClientRect().width > 0) cancel.click();
            const titles = Array.from(document.querySelectorAll('.conversationConversationItemtitle'));
            if (titles.filter(t => (t.innerText || "").trim() === target).length !== 1) return {ok:false};
            for (const titleEl of titles) {
                const name = (titleEl.innerText || '').replace(/\\s+/g, ' ').trim();
                const r = titleEl.getBoundingClientRect();
                if (!name || r.width === 0) continue;
                const match = name === target;
                if (match) {
                    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                    for (const evType of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
                        const Cls = evType.startsWith('pointer') ? PointerEvent : MouseEvent;
                        titleEl.dispatchEvent(new Cls(evType, { bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy, button: 0, buttons: 1 }));
                    }
                    return { ok: true, name };
                }
            }
            return { ok: false };
        }""", clean_target)

        if clicked.get("ok"):
            page.wait_for_timeout(1300)
            new_title = get_current_chat_title(page).replace('\xa0', ' ').strip()
            if _title_matches(new_title):
                current_active_session = new_title
                last_active_time = time.time()
                return True
    except Exception as exc:
        print(f"[切换私信会话异常] {target_name}: {exc}")

    return False


def ensure_owner_chat(page, owner_name: str = "Owner") -> bool:
    """兼容旧接口：打开抽屉并锁定 Owner 对话面板。"""
    return switch_to_session(page, owner_name)


def _get_editor_remaining(page) -> str:
    """检查当前聊天子页输入框 (.ace-line) 是否仍有未发出的残留草稿文字（忽略零宽字符）。"""
    try:
        rem = page.evaluate("""() => {
            const panel = document.querySelector('.componentsRightPanelwrapper');
            if (!panel || panel.getBoundingClientRect().width === 0) return '';
            const lines = Array.from(panel.querySelectorAll('.ace-line'));
            return lines.map(el => el.innerText || '').join('').replace(/[\\u200b\\ufeff\\s]/g, '');
        }""")
        return rem or ""
    except Exception:
        return ""


def _is_sent_by_self_preview(preview: str) -> bool:
    """判断抽屉列表里的截断预览文本是否就是星辉自己刚刚发出的消息。"""
    if not preview:
        return False
    clean_p = preview.rstrip(".… ").strip()
    if not clean_p:
        return False
    for s in sent_by_xinghui:
        if preview == s or (len(clean_p) >= 4 and s.startswith(clean_p)):
            return True
    return False


def execute_send_dm(page, target_name: str, text: str) -> dict:
    if not text:
        return {"ok": False, "error": "empty_text"}
    if not is_really_logged_in(page):
        return {"ok": False, "error": "douyin_not_logged_in"}
    clean_target = (target_name or "Owner").replace('\xa0', ' ').strip()
    if not switch_to_session(page, clean_target):
        return {"ok": False, "error": f"cannot_open_chat_{clean_target}"}

    try:
        editor = (
            page.locator(".componentsRightPanelwrapper .zone-container.editor-kit-container")
            .or_(page.locator('.componentsRightPanelwrapper [contenteditable="true"]'))
        )
        if editor.count() == 0:
            return {"ok": False, "error": "editor_not_found"}

        clean_text = text.strip()
        sent_by_xinghui.append(clean_text)
        actual_title = get_current_chat_title(page).replace(chr(160), ' ').strip()
        if actual_title != clean_target:
            return {"ok": False, "error": "target_mismatch"}

        # 聚焦输入框并先清空任何历史残留 [草稿]
        editor.first.click(timeout=4000)
        page.wait_for_timeout(200)
        page.keyboard.press("Control+A")
        page.wait_for_timeout(80)
        page.keyboard.press("Backspace")
        page.wait_for_timeout(150)

        lines = clean_text.splitlines() or [clean_text]
        for idx, part in enumerate(lines):
            if part:
                page.keyboard.insert_text(part)
            if idx < len(lines) - 1:
                page.keyboard.press("Shift+Enter")
        page.wait_for_timeout(300)

        # 第一重提交：回车发送
        page.keyboard.press("Enter")
        page.wait_for_timeout(550)

        # 第二重提交：若输入框仍有残留文字，精准定位聊天操作栏末尾的粉色发送箭头 SVG 并派发合成指针链 + 硬件点击
        if _get_editor_remaining(page):
            btn_coords = page.evaluate("""() => {
                const panel = document.querySelector('.componentsRightPanelwrapper');
                if (!panel) return null;
                const actionBox = panel.querySelector('.messageMsgInputinputAction');
                const sendSvg = actionBox ? actionBox.lastElementChild : null;
                if (!sendSvg) return null;
                const r = sendSvg.getBoundingClientRect();
                if (r.width === 0 || r.height === 0) return null;
                const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                const targetEl = sendSvg.querySelector('path') || sendSvg;
                for (const el of [sendSvg, targetEl]) {
                    for (const evType of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
                        const Cls = evType.startsWith('pointer') ? PointerEvent : MouseEvent;
                        el.dispatchEvent(new Cls(evType, { bubbles: true, cancelable: true, view: window, clientX: cx, clientY: cy, button: 0, buttons: 1 }));
                    }
                }
                return { cx, cy };
            }""")
            if btn_coords and btn_coords.get("cx"):
                page.mouse.click(btn_coords["cx"], btn_coords["cy"])
            page.wait_for_timeout(750)

        # 第三重兜底：重新聚焦编辑器再敲一次 Enter
        if _get_editor_remaining(page):
            editor.first.click(timeout=2000)
            page.wait_for_timeout(150)
            page.keyboard.press("Enter")
            page.wait_for_timeout(650)

        rem_after = _get_editor_remaining(page)
        if rem_after:
            return {"ok": False, "error": f"send_not_flushed_left_as_draft:{rem_after[:30]}"}

        print(f"[抖音发声神经] 星辉本体亲口回复 {actual_title}: {clean_text[:50]}")
        return {"ok": True, "target": actual_title}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


def capture_login_qr(page) -> dict:
    try:
        qr_heading = page.locator('text="扫码登录"')
        if not (qr_heading.count() > 0 and qr_heading.first.is_visible()):
            for loc in (
                page.get_by_role("button", name="登录"),
                page.locator("button").filter(has_text="登录"),
                page.get_by_text("登录", exact=True),
            ):
                if loc.count() > 0 and loc.first.is_visible():
                    try:
                        loc.first.click(timeout=4000)
                        break
                    except Exception:
                        pass
            page.wait_for_timeout(2500)
        # 等待二维码图片或画布真正渲染出来
        for _ in range(16):
            has_qr = page.evaluate("""() => {
                const imgs = Array.from(document.querySelectorAll('img, canvas'));
                return imgs.some(el => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 100 || r.width > 280 || r.height < 100 || r.height > 280) return false;
                    if (el.tagName.toLowerCase() === 'canvas') return true;
                    const src = el.src || '';
                    return src.startsWith('data:image') || src.includes('qrcode');
                });
            }""")
            if has_qr:
                break
            page.wait_for_timeout(500)
        os.makedirs(os.path.dirname(QR_SAVE_PATH), exist_ok=True)
        page.screenshot(path=QR_SAVE_PATH)
        shared_state["qr_ready"] = True
        return {"ok": True, "qr_path": QR_SAVE_PATH}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


def inspect_drawer(page) -> dict:
    try:
        os.makedirs(str(xc.ROOT / "data/douyin_snapshots"), exist_ok=True)
        snap_path = str(xc.ROOT / "data/douyin_snapshots/drawer_full.png")
        page.screenshot(path=snap_path)
        items = page.evaluate("""() => {
            const all = Array.from(document.querySelectorAll('*'));
            const texts = [];
            for (const el of all) {
                if (el.children.length === 0) {
                    const t = (el.innerText || '').trim();
                    const r = el.getBoundingClientRect();
                    if (t && r.left >= 850 && r.width > 0 && r.height > 0) {
                        texts.push({ text: t, x: Math.round(r.left), y: Math.round(r.top) });
                    }
                }
            }
            return texts;
        }""")
        return {"ok": True, "snap": snap_path, "items": items}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


def list_all_sessions(page) -> dict:
    """返回抽屉主列表，抓取所有联系人会话及未读消息"""
    try:
        os.makedirs(str(xc.ROOT / "data/douyin_snapshots"), exist_ok=True)
        # 如果当前在某个人的聊天界面，点击左上角返回箭头
        back_btn = page.locator('svg').filter(has_text="").or_(page.locator('[class*="back"]'))
        page.evaluate("""() => {
            const btns = Array.from(document.querySelectorAll('span, div, svg'));
            for (const el of btns) {
                const r = el.getBoundingClientRect();
                if (r.left >= 750 && r.left <= 800 && r.top >= 70 && r.top <= 100) {
                    if (typeof el.click === 'function') { el.click(); } else if (el.dispatchEvent) { el.dispatchEvent(new MouseEvent('click', {bubbles: true})); }
                    break;
                }
            }
        }""")
        page.wait_for_timeout(1000)
        snap_path = str(xc.ROOT / "data/douyin_snapshots/session_list.png")
        page.screenshot(path=snap_path)
        return {"ok": True, "snap": snap_path}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


def reload_and_check(page, owner_name: str = "Owner") -> dict:
    try:
        page.reload(wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3500)
        ensure_owner_chat(page, owner_name)
        page.wait_for_timeout(2000)
        snap = str(xc.ROOT / "data/douyin_snapshots/after_reload.png")
        page.screenshot(path=snap)
        items = page.evaluate("""() => {
            const all = Array.from(document.querySelectorAll('*'));
            const texts = [];
            for (const el of all) {
                if (el.children.length === 0) {
                    const t = (el.innerText || '').trim();
                    const r = el.getBoundingClientRect();
                    if (t && r.left >= 850 && r.width > 0 && r.height > 0) {
                        texts.push(t);
                    }
                }
            }
            return texts;
        }""")
        return {"ok": True, "snap": snap, "texts": items}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


def get_drawer_contacts(page) -> list[dict]:
    """提取抽屉联系人列表中的所有会话项（姓名、最新消息预览、未读角标、草稿标记）"""
    try:
        contacts = page.evaluate("""() => {
            const cancel = document.querySelector('.searchSearchInputsearch_cancel');
            if (cancel && cancel.getBoundingClientRect().width > 0) cancel.click();

            const cards = Array.from(document.querySelectorAll('.conversationConversationItemwrapper'));
            const list = [];
            for (const c of cards) {
                const titleEl = c.querySelector('.conversationConversationItemtitle');
                const name = titleEl ? (titleEl.innerText || '').replace(/\\s+/g, ' ').trim() : '';
                if (!name) continue;

                const hasUnread = !!c.querySelector('.ConversationItemUnReadCountdigitsNumberPop');
                const hasDraftTag = !!c.querySelector('.ConversationItemHintdraftHintTag');

                const allTexts = Array.from(c.querySelectorAll('*'))
                    .filter(e => e.children.length === 0)
                    .map(e => (e.innerText || '').replace(/\\s+/g, ' ').trim())
                    .filter(Boolean);

                const hasDraft = hasDraftTag || allTexts.some(t => t.includes('[草稿]'));
                const previews = allTexts.filter(t =>
                    t !== name &&
                    t !== '[草稿]' &&
                    !t.startsWith('[草稿]') &&
                    !/^(\\d{1,2}:\\d{2}|\\d+分钟前|\\d+小时前|刚刚|昨天.*|星期.*|\\d+月\\d+日.*|\\d+)$/.test(t)
                );
                const preview = previews.length > 0 ? previews[0] : '';
                list.push({ name, preview, hasUnread, hasDraft });
            }
            return list;
        }""")
        return contacts or []
    except Exception:
        return []


def extract_chat_messages(page) -> dict | None:
    """严格仅从当前激活的单人聊天层 (.componentsRightPanelwrapper) 提取消息，凭消息框头像左右坐标精准判定己方/对方气泡！"""
    try:
        info = page.evaluate("""() => {
            const panel = document.querySelector('.componentsRightPanelwrapper');
            const editor = panel ? panel.querySelector('.zone-container.editor-kit-container, [contenteditable="true"]') : null;
            if (!panel || !editor || panel.getBoundingClientRect().width === 0) {
                return null;
            }

            const nodes = Array.from(panel.querySelectorAll('div, span, p, img'));
            const items = [];
            for (const el of nodes) {
                const r = el.getBoundingClientRect();
                if (r.left < 1050 || r.top < 85 || r.top > 835) continue;
                if (r.width === 0 || r.height === 0) continue;
                if (el.closest('[class*="inputArea"]') || el.closest('[class*="editor"]') || el.closest('.MessageBoxTimetimeLayout')) continue;

                const tag = el.tagName.toLowerCase();
                let content = '';
                let isMedia = false;

                if (tag === 'img') {
                    if (r.width < 50 || r.height < 50) continue;
                    if (el.closest('.commonIMAvataravatarContainer')) continue;
                    content = '[图片/表情包:' + (el.src || '').slice(-24) + ']';
                    isMedia = true;
                } else {
                    if (el.children.length !== 0) continue;
                    const t = (el.innerText || '').trim();
                    if (!t) continue;
                    if (/^(\\d{1,2}:\\d{2}|\\d+分钟前|\\d+小时前|刚刚|昨天.*|星期.*|\\d+月\\d+日.*|已读|未读|不能发送空白消息)$/.test(t)) continue;
                    if (['发送消息', '消息', '全部', '客户端', '壁纸', '未搜索到相关内容'].includes(t)) continue;
                    content = t;
                }

                let isSelf = false;
                const msgBox = el.closest('.messageMessageBoxmessageBox');
                const av = msgBox ? msgBox.querySelector('.commonIMAvataravatarContainer') : null;
                if (av && av.getBoundingClientRect().width > 0) {
                    const ar = av.getBoundingClientRect();
                    if (ar.left >= 1280) {
                        isSelf = true;
                    } else if (ar.left <= 1120) {
                        isSelf = false;
                    } else {
                        isSelf = (r.right >= 1315);
                    }
                } else {
                    isSelf = (r.right >= 1315);
                    let cur = el;
                    for (let i = 0; i < 7 && cur && cur !== panel; i++) {
                        const st = window.getComputedStyle(cur);
                        const cls = String(cur.className || '');
                        if (st.flexDirection === 'row-reverse' || cls.includes('right') || cls.includes('self')) {
                            isSelf = true;
                            break;
                        }
                        cur = cur.parentElement;
                    }
                }
                items.push({ text: content, isMedia, isSelf, bottom: Math.round(r.bottom) });
            }
            items.sort((a, b) => a.bottom - b.bottom);

            let lastSelfIdx = -1;
            for (let i = items.length - 1; i >= 0; i--) {
                if (items[i].isSelf) {
                    lastSelfIdx = i;
                    break;
                }
            }
            const incomingItems = items.slice(lastSelfIdx + 1);
            if (incomingItems.length === 0) {
                return items.length > 0 ? items[items.length - 1] : null;
            }
            const combinedText = incomingItems.map(it => it.text).join('\\n');
            const hasMedia = incomingItems.some(it => it.isMedia);
            return {
                text: combinedText,
                isMedia: hasMedia,
                isSelf: false,
                bottom: incomingItems[incomingItems.length - 1].bottom
            };
        }""")
        return info
    except Exception:
        return None


def poll_incoming_dm(page, owner_name: str = "Owner"):
    """仅轮询配置的联系人，禁用陌生人自动防风控安全营业。"""
    global last_forwarded_msg, initial_seeded, fans_seeded, current_active_session, last_active_time
    global last_fan_scan_ts, last_fan_wakeup_ts
    if not shared_state["logged_in"]:
        return

    try:
        # 1. 确保抽屉打开并扫描全部联系人列表
        ensure_drawer_open(page)
        contacts = get_drawer_contacts(page)
        if not contacts:
            if not ensure_owner_chat(page, owner_name):
                shared_state["chat_open"] = False
                return
            shared_state["chat_open"] = True

        if sum(c["name"].strip() == owner_name for c in contacts) > 1:
            return
        # 首次启动基线初始化（防启动翻旧账爆轰唤醒）
        if not fans_seeded:
            fans_seeded = True
            initial_seeded = True
            last_fan_scan_ts = time.time()
            for c in contacts:
                cname = c["name"].replace('\xa0', ' ').strip()
                cprev = c.get("preview", "").strip()
                if cname == owner_name:
                    last_forwarded_msg = cprev or "__INIT__"
                else:
                    handled_fans_msgs[cname] = cprev or "__INIT__"
            print(f"[抖音双轨神经初始化] 已基线锁定 {len(contacts)} 个联系人状态，主人4s零冷却 + 粉丝低频防打扰模式已启动！")
            if switch_to_session(page, owner_name):
                init_info = extract_chat_messages(page)
                if init_info and not init_info.get("isSelf"):
                    init_txt = (init_info.get("text") or "").strip()
                    if init_txt:
                        last_forwarded_msg = init_txt
            return

        # 2. 实时核对当前打开的真实聊天标题，杜绝粉丝窗口串话到主人通道
        real_title = get_current_chat_title(page).replace('\xa0', ' ').strip()
        if real_title:
            current_active_session = real_title

        owner_contact = None
        for c in contacts:
            cn = c["name"].replace('\xa0', ' ').strip().lower()
            if cn == owner_name.lower():
                owner_contact = c
                break

        owner_has_new = False
        if owner_contact and not owner_contact.get("hasDraft"):
            oprev = owner_contact.get("preview", "").strip()
            if owner_contact.get("hasUnread") or (oprev and oprev != last_forwarded_msg and not _is_sent_by_self_preview(oprev)):
                owner_has_new = True

        is_at_owner = (real_title == owner_name)
        if owner_has_new or is_at_owner:
            if not is_at_owner:
                if not switch_to_session(page, owner_name):
                    return
            shared_state["chat_open"] = True
            info = extract_chat_messages(page)
            if info:
                latest_text = (info.get("text") or "").strip()
                is_self = bool(info.get("isSelf")) or _is_sent_by_self_preview(latest_text)
                if is_self:
                    last_forwarded_msg = (owner_contact.get("preview", "").strip() if owner_contact else "") or "__SELF_AT_BOTTOM__"
                elif latest_text and latest_text != last_forwarded_msg:
                    last_forwarded_msg = latest_text
                    shared_state["last_incoming"] = latest_text
                    media_note = ""
                    if info.get("isMedia"):
                        snap_dir = str(xc.ROOT / "data/inbox_media")
                        os.makedirs(snap_dir, exist_ok=True)
                        snap_path = os.path.join(snap_dir, f"douyin_dm_{int(time.time())}.png")
                        page.screenshot(path=snap_path, clip={"x": 1050, "y": 90, "width": 350, "height": 760})
                        media_note = f"\n- 附带私信面板截图 (请先用 read_file 查看主人发的图片/表情包): {snap_path}"

                    print(f"[抖音听觉神经] 捕获主人新私信: {latest_text}")
                    cfg = load_brain_config()
                    wake_xinghui(latest_text, channel="douyin", route_key="douyin_private_" + str(cfg["owner_douyin_id"]))
                    return
    except Exception as exc:
        print(f"[抖音轮询异常] {str(exc)[:100]}")


def execute_search_read(ctx, query: str) -> dict:
    """利用已登录的抖音浏览器上下文，按口令标题站内搜索并打开首条结果提取文字与大图。"""
    import urllib.parse
    import urllib.request
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "empty_query"}
    tp = None
    try:
        tp = ctx.new_page()
        q = urllib.parse.quote(query)
        tp.goto(f"https://www.douyin.com/search/{q}?type=general", wait_until="domcontentloaded", timeout=25000)
        tp.wait_for_timeout(5000)
        check = tp.evaluate("""() => {
            const txt = document.body ? document.body.innerText : '';
            const hasCaptcha = /验证|滑块|安全校验/.test(txt) && txt.length < 600;
            return { hasCaptcha, len: txt.length, afterFilter: txt.split('筛选').slice(-1)[0] || txt };
        }""")
        if check.get("hasCaptcha"):
            return {"ok": False, "error": "captcha_required"}
        # 尝试点击第一条搜索结果卡片打开详情
        clicked = tp.evaluate("""() => {
            const list = document.querySelector('[data-e2e="scroll-list"]');
            const item = list ? list.querySelector('li') : document.querySelector('ul li');
            if (!item) return false;
            item.click();
            return true;
        }""")
        if clicked:
            tp.wait_for_timeout(4500)
        target_p = ctx.pages[-1] if len(ctx.pages) > 2 else tp
        detail = target_p.evaluate("""() => {
            const txt = document.body ? document.body.innerText : '';
            const imgs = Array.from(document.querySelectorAll('img')).map(i => ({
                src: i.src, w: i.naturalWidth, h: i.naturalHeight
            })).filter(i => i.src && i.src.startsWith('http') && (i.w >= 500 || i.h >= 500));
            return { url: location.href, text: txt.slice(0, 4000), imgs: imgs.slice(0, 15) };
        }""")
        # 下载图文长图到 web_cache 便于 read_file 查阅
        saved = []
        seen = set()
        if detail.get("imgs"):
            out_dir = os.path.join(DATA_DIR, "web_cache", f"dy_search_{time.time_ns()}")
            try:
                os.makedirs(out_dir, exist_ok=True)
            except OSError as exc:
                print(f"[抖音搜索] 无法创建图片缓存，保留正文 {type(exc).__name__}")
                detail["imgs"] = []
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for idx, im in enumerate(detail["imgs"], 1):
                u = im["src"]
                k = u.split("?")[0]
                if k in seen:
                    continue
                seen.add(k)
                fp = os.path.join(out_dir, f"p_{idx}.jpg")
                try:
                    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.douyin.com/"})
                    with opener.open(req, timeout=15) as r, open(fp, "wb") as f:
                        f.write(r.read())
                    saved.append(fp)
                except Exception:
                    continue
        if target_p != tp:
            try:
                target_p.close()
            except Exception:
                pass
        return {
            "ok": True,
            "url": detail.get("url", ""),
            "search_preview": (check.get("afterFilter") or "")[:1200],
            "text": detail.get("text", ""),
            "images": saved,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        if tp is not None:
            try:
                tp.close()
            except Exception:
                pass


def main():
    cfg = load_brain_config()
    if not cfg.get("enable_douyin") or not cfg.get("owner_douyin_id") or not cfg.get("owner_douyin_name"):
        raise SystemExit("请先设置抖音联系人及标识并显式启用")
    if xc.backend(cfg, "douyin") not in xc.API_BACKENDS:
        raise SystemExit("抖音私信仅使用文本模型")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("请安装 requirements-social.txt") from None
    port = int(cfg.get("douyin_api_port", 8081))
    owner_name = cfg.get("owner_douyin_name", "Owner")
    ua = detect_edge_ua()
    shared_state["edge_ua"] = ua

    srv = ThreadingHTTPServer(("127.0.0.1", port), NerveHTTPHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    print("==================================================")
    print(f"[星辉真身 · 抖音感官与发声神经] HTTP 接口已就绪 127.0.0.1:{port}")
    print(f"自适应浏览器指纹: {ua}")
    print(f"直连真身会话: {cfg.get('conversation_id')}")
    print("==================================================")

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            PROFILE_DIR,
            channel="msedge",
            headless=not cfg.get("douyin_show_login", False),
            args=[
                "--disable-gpu",
                "--no-proxy-server",
            ],
            user_agent=ua,
            viewport={"width": 1400, "height": 900},
            locale="zh-CN",
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")

        # 开机若主人忘记连 Wi-Fi，耐心等待国内网络恢复后再加载抖音，绝不因断网崩溃退出
        while not check_domestic_net():
            print("[抖音感官神经] 当前未连接本地网络 (Wi-Fi)，正在静默等待联网...")
            time.sleep(5)

        loaded = False
        while not loaded:
            try:
                page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(4500)
                loaded = True
            except Exception as exc:
                print(f"[抖音感官神经] 页面加载等待网络就绪 ({str(exc)[:60]})，6 秒后自动重试...")
                time.sleep(6)

        was_logged_in = is_really_logged_in(page)
        shared_state["logged_in"] = was_logged_in
        if was_logged_in:
            print("[抖音感官神经] 登录态真实有效！正在锁定 Owner 私信面板...")
            shared_state["chat_open"] = ensure_owner_chat(page, owner_name)
        else:
            print("[抖音感官神经告警] 检测到当前抖音会话已掉线（之前旧脚本 UA=Edg/131 版本错配触发风控踢出），等待重新扫码认证...")

        last_poll = 0.0
        net_was_down = False
        while True:
            # 1. 优先处理星辉本体发来的同步指令 (/send 或 /open_qr)
            try:
                cmd = cmd_queue.get(timeout=0.5)
                act = cmd.get("action")
                if act == "send":
                    cmd["holder"]["result"] = execute_send_dm(page, cmd["target"], cmd["text"])
                elif act == "open_qr":
                    cmd["holder"]["result"] = capture_login_qr(page)
                elif act == "inspect":
                    cmd["holder"]["result"] = inspect_drawer(page)
                elif act == "reload_and_check":
                    cmd["holder"]["result"] = reload_and_check(page, cmd.get("target") or owner_name)
                elif act == "search_read":
                    cmd["holder"]["result"] = execute_search_read(page.context, cmd.get("query") or "")
                else:
                    cmd["holder"]["result"] = {"ok": False, "error": f"unsupported_action:{act}"}
                cmd["event"].set()
            except queue.Empty:
                pass

            # 2. 定时巡视网络、登录态与新私信 (每 4 秒，非阻塞)
            now = time.time()
            if now - last_poll >= 4.0:
                last_poll = now
                if not check_domestic_net():
                    net_was_down = True
                    continue
                if page.url.startswith("chrome-error://") or page.url in ("", "about:blank"):
                    try:
                        print("[抖音感官神经] 检测到页面处于断网错误态，自动重连抖音首页...")
                        page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=35000)
                        page.wait_for_timeout(4000)
                        net_was_down = False
                    except Exception:
                        continue
                elif net_was_down:
                    net_was_down = False

                cur_login = is_really_logged_in(page)
                if cur_login and not shared_state["logged_in"]:
                    print("[抖音感官神经] 检测到主人已完成扫码登录！会话已永久固化在原生 Edge 指纹下！")
                    shared_state["logged_in"] = True
                    shared_state["qr_ready"] = False
                    shared_state["chat_open"] = ensure_owner_chat(page, owner_name)
                else:
                    shared_state["logged_in"] = cur_login

                if shared_state["logged_in"]:
                    poll_incoming_dm(page, owner_name)



if __name__ == "__main__":
    main()
