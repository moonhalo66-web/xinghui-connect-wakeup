"""可选 B 站私信服务。仅允许已配置的收件人，公开操作默认关闭。"""
from __future__ import annotations

import xh_config as xc

import argparse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import queue
import random
import re
import socket
import sys
import threading
import time
import uuid
import urllib.request
import requests

if sys.platform == "win32":
    try:
        if sys.stdout:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if sys.stderr:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from brain_wakeup import check_domestic_net, load_brain_config, wake_xinghui

BASE_DIR = str(xc.ROOT)
DATA_DIR = os.path.join(BASE_DIR, "data")
COOKIES_FILE = os.path.join(DATA_DIR, "bilibili_cookies.json")
INFO_FILE = os.path.join(DATA_DIR, "bilibili_info.json")
LOG_FILE = os.path.join(DATA_DIR, "bilibili_nerve.log")

# 粉丝/陌生人低频防打扰阈值（主人 Owner 保持 0 秒极速直通最高优先级）
FAN_SCAN_INTERVAL = 120.0     # 每 2 分钟巡检一次粉丝私信
FAN_GLOBAL_COOLDOWN = 120.0   # 全局粉丝两次唤醒间隔至少 2 分钟
FAN_USER_COOLDOWN = 600.0     # 同一位粉丝私信冷却 10 分钟
FAN_DAILY_MAX = 5             # 同一位粉丝单日最多自动唤醒回复 5 次

shared_state = {
    "logged_in": False,
    "uid": 0,
    "uname": "",
    "unread_msg": 0,
    "unread_reply": 0,
    "unread_at": 0,
    "last_check_ts": 0.0,
}

from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

session_lock = threading.Lock()
http_session = requests.Session()
http_session.trust_env = False  # 直连国内 B 站接口，杜绝梯子代理断连
_bili_retry = Retry(
    total=2,
    connect=2,
    read=1,
    backoff_factor=0.6,
    status_forcelist=(500, 502, 503, 504),
    allowed_methods=frozenset(["GET", "POST"]),
)
_bili_adapter = HTTPAdapter(max_retries=_bili_retry, pool_connections=4, pool_maxsize=8)
http_session.mount("https://", _bili_adapter)
http_session.mount("http://", _bili_adapter)
http_session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36 Edg/128.0.0.0"
    ),
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
    "Connection": "close",
})

# 记录已处理过的消息序列号与事件ID，防止重复唤醒
handled_msg_keys: deque[str] = deque(maxlen=500)
handled_reply_ids: deque[int] = deque(maxlen=500)
handled_at_ids: deque[int] = deque(maxlen=500)
fans_cooldown: dict[str, float] = {}
fans_daily_count: dict[str, dict[str, int]] = {}
last_fan_wakeup_ts: float = 0.0
initial_seeded: bool = False


_log_lock = threading.Lock()
_STDOUT_REDIRECTED_TO_LOG: bool | None = None


def log(msg: str):
    global _STDOUT_REDIRECTED_TO_LOG
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    with _log_lock:
        if _STDOUT_REDIRECTED_TO_LOG is None:
            fd = None
            try:
                if sys.stdout and not sys.stdout.isatty() and os.path.exists(LOG_FILE):
                    fd = os.open(LOG_FILE, os.O_RDONLY)
                    _STDOUT_REDIRECTED_TO_LOG = os.path.sameopenfile(sys.stdout.fileno(), fd)
                else:
                    _STDOUT_REDIRECTED_TO_LOG = False
            except Exception:
                _STDOUT_REDIRECTED_TO_LOG = False
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except Exception:
                        pass
        try:
            print(line, flush=True)
        except Exception:
            pass
        if not _STDOUT_REDIRECTED_TO_LOG:
            try:
                with open(LOG_FILE, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:
                pass


_interactive_session = None


def interactive_login():
    """Fresh, visible browser for this invocation only. Never open an existing browser profile."""
    global _interactive_session
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("请先运行 python install.py --social，并安装 Microsoft Edge") from None
    print("请在专用 Edge 窗口登录机器人自己的 B 站账号。登录状态仅供本次运行。")
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=False)
        try:
            context = browser.new_context()
            page = context.new_page()
            page.goto("https://www.bilibili.com/", wait_until="domcontentloaded", timeout=45000)
            input("确认已登录正确账号后按回车验证，取消按 Ctrl+C。")
            # Only use the application's new in-memory session, restricted to Bilibili.
            _interactive_session = {item["name"]: item["value"]
                                    for item in context.cookies(["https://api.bilibili.com/"])
                                    if item["name"] in {"SESSDATA", "bili_jct", "DedeUserID"}
                                    and item["domain"].lstrip(".") == "bilibili.com"}
        finally:
            browser.close()
    return verify_login()


def load_cookies() -> dict:
    if _interactive_session is not None:
        return _interactive_session
    if os.path.exists(COOKIES_FILE):
        try:
            with open(COOKIES_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            log(f"读取 cookies 失败: {e}")
    return {}


def apply_cookies_to_session() -> bool:
    cookie_dict = load_cookies()
    if not cookie_dict or "SESSDATA" not in cookie_dict or "bili_jct" not in cookie_dict:
        shared_state["logged_in"] = False
        return False
    with session_lock:
        http_session.cookies.clear()
        for k, v in cookie_dict.items():
            http_session.cookies.set(k, v, domain=".bilibili.com")
    return True


def verify_login() -> bool:
    shared_state["login_invalid"] = False
    if not apply_cookies_to_session():
        shared_state["login_invalid"] = True
        shared_state["logged_in"] = False
        return False
    try:
        url = "https://api.bilibili.com/x/web-interface/nav"
        with session_lock:
            resp = http_session.get(url, timeout=10)
        data = resp.json()
        if data.get("code") == 0 and data.get("data", {}).get("isLogin"):
            user_data = data["data"]
            expected = str(xc.config().get("bot_bilibili_id") or "")
            if not expected or expected != str(user_data.get("mid")):
                shared_state["logged_in"] = False
                shared_state["login_invalid"] = True
                log("当前账号与 bot_bilibili_id 不符，已停止接入")
                return False
            shared_state["logged_in"] = True
            shared_state["uid"] = user_data.get("mid", 0)
            shared_state["uname"] = user_data.get("uname", "")
            return True
        else:
            shared_state["logged_in"] = False
            shared_state["login_invalid"] = (data.get("data") or {}).get("isLogin") is False or data.get("code") == -101
            return False
    except Exception as e:
        _log_err_throttled("验证登录异常", e)
        return False


def get_csrf() -> str:
    cookies = load_cookies()
    return cookies.get("bili_jct", "")


# ==============================
# 发声与动作执行接口 (Motor)
# ==============================

def api_send_private_msg(receiver_id: int | str, text: str) -> dict:
    """发送 B站 私信"""
    if not shared_state["logged_in"]:
        if not verify_login():
            return {"ok": False, "error": "not_logged_in"}

    csrf = get_csrf()
    my_uid = shared_state["uid"]
    url = "https://api.vc.bilibili.com/web_im/v1/web_im/send_msg"
    payload = {
        "msg[sender_uid]": my_uid,
        "msg[receiver_id]": int(receiver_id),
        "msg[receiver_type]": 1,
        "msg[msg_type]": 1,
        "msg[msg_status]": 0,
        "msg[content]": json.dumps({"content": text}, ensure_ascii=False),
        "msg[timestamp]": int(time.time()),
        "msg[new_face_version]": 0,
        "msg[dev_id]": str(uuid.uuid4()),
        "csrf": csrf,
        "csrf_token": csrf,
    }
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": "https://message.bilibili.com/",
        "Origin": "https://message.bilibili.com",
    }
    try:
        with session_lock:
            resp = http_session.post(url, data=payload, headers=headers, timeout=15)
        res_json = resp.json()
        if res_json.get("code") == 0:
            m_key = str(res_json.get("data", {}).get("msg_key") or "")
            if m_key:
                handled_msg_keys.append(m_key)
            return {"ok": True, "msg_key": m_key}
        return {"ok": False, "code": res_json.get("code"), "message": res_json.get("message")}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def api_send_dynamic(text: str) -> dict:
    """发布纯文字动态"""
    if not shared_state["logged_in"]:
        if not verify_login():
            return {"ok": False, "error": "not_logged_in"}

    csrf = get_csrf()
    url = "https://api.vc.bilibili.com/dynamic_svr/v1/dynamic_svr/create"
    payload = {
        "dynamic_id": 0,
        "type": 4,
        "rid": 0,
        "content": text,
        "csrf": csrf,
        "csrf_token": csrf,
    }
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": "https://t.bilibili.com/",
        "Origin": "https://t.bilibili.com",
    }
    try:
        with session_lock:
            resp = http_session.post(url, data=payload, headers=headers, timeout=15)
        res_json = resp.json()
        if res_json.get("code") == 0:
            return {"ok": True, "dynamic_id": res_json.get("data", {}).get("dynamic_id")}
        return {"ok": False, "code": res_json.get("code"), "message": res_json.get("message")}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def api_send_comment(oid: int | str, text: str, comment_type: int = 1, root: int = 0, parent: int = 0) -> dict:
    """发表视频或动态评论 (type=1为视频, type=11/17为动态)"""
    if not shared_state["logged_in"]:
        if not verify_login():
            return {"ok": False, "error": "not_logged_in"}

    csrf = get_csrf()
    url = "https://api.bilibili.com/x/v2/reply/add"
    payload = {
        "oid": int(oid),
        "type": comment_type,
        "message": text,
        "root": root,
        "parent": parent,
        "csrf": csrf,
    }
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": "https://www.bilibili.com/",
        "Origin": "https://www.bilibili.com",
    }
    try:
        with session_lock:
            resp = http_session.post(url, data=payload, headers=headers, timeout=15)
        res_json = resp.json()
        if res_json.get("code") == 0:
            return {"ok": True, "rpid": res_json.get("data", {}).get("rpid")}
        return {"ok": False, "code": res_json.get("code"), "message": res_json.get("message")}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def api_send_danmaku(room_id: int | str, text: str) -> dict:
    """发送直播间弹幕"""
    if not shared_state["logged_in"]:
        if not verify_login():
            return {"ok": False, "error": "not_logged_in"}

    csrf = get_csrf()
    url = "https://api.live.bilibili.com/msg/send"
    payload = {
        "roomid": int(room_id),
        "msg": text,
        "color": 16777215,
        "fontsize": 25,
        "mode": 1,
        "bubble": 0,
        "rnd": int(time.time()),
        "csrf": csrf,
        "csrf_token": csrf,
    }
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": f"https://live.bilibili.com/{room_id}",
        "Origin": "https://live.bilibili.com",
    }
    try:
        with session_lock:
            resp = http_session.post(url, data=payload, headers=headers, timeout=15)
        res_json = resp.json()
        if res_json.get("code") == 0:
            return {"ok": True}
        return {"ok": False, "code": res_json.get("code"), "message": res_json.get("message")}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ==============================
# 感官轮询与唤醒循环 (Sensory Nerve)
# ==============================

def check_private_messages():
    """轮询私信会话列表并唤醒星辉"""
    global last_fan_wakeup_ts, initial_seeded
    if not shared_state["logged_in"]:
        return

    cfg = load_brain_config()
    owner_bili_id = int(cfg.get("owner_bilibili_id", ""))

    try:
        url = "https://api.vc.bilibili.com/session_svr/v1/session_svr/get_sessions?session_type=1&group_fold=1&unrefreshed_num=0"
        with session_lock:
            resp = http_session.get(url, timeout=12)
        data = resp.json()
        if data.get("code") != 0:
            if data.get("code") == -101:
                shared_state["logged_in"] = False
            return

        session_list = data.get("data", {}).get("session_list") or []
        system_msg_dict = data.get("data", {}).get("system_msg") or {}
        system_uids = {int(v) for v in system_msg_dict.values() if v}

        # 首次启动：只记录已存在消息的 key，防止启动瞬间把历史私信一股脑当新消息唤醒
        if not initial_seeded:
            for s in session_list:
                last_msg = s.get("last_msg") or {}
                mkey = str(last_msg.get("msg_key") or last_msg.get("msg_seq") or "")
                if mkey:
                    handled_msg_keys.append(mkey)
            initial_seeded = True
            log("私信历史消息基线已建立完成喵~")
            return

        now = time.time()
        for s in session_list:
            talker_id = s.get("talker_id", 0)
            unread_count = s.get("unread_count", 0)
            last_msg = s.get("last_msg") or {}
            mkey = str(last_msg.get("msg_key") or last_msg.get("msg_seq") or "")
            if not mkey or mkey in handled_msg_keys:
                continue

            # 标记已读过
            handled_msg_keys.append(mkey)

            # 过滤官方系统通知号/系统推送/卡片通知，避免当成普通粉丝唤醒
            sys_type = s.get('system_msg_type', 0)
            if sys_type != 0 or talker_id in system_uids or last_msg.get('msg_type') == 10:
                continue

            # 过滤自己发送的消息（防止回音壁死循环）
            msg_sender = int(last_msg.get("sender_uid") or 0)
            my_uid = int(shared_state.get("uid") or 0)
            if msg_sender and my_uid and msg_sender == my_uid:
                continue

            # 解析消息内容
            msg_type = last_msg.get("msg_type")
            raw_content = last_msg.get("content") or ""
            text_content = ""
            # 忽略官方系统通知与系统号
            if talker_id in xc.config().get("ignored_bilibili", []):
                continue

            if msg_type == 1:
                try:
                    c_json = json.loads(raw_content)
                    # 如果是系统卡片推送，跳过
                    if "jump_uri" in c_json or "jump_uri_config" in c_json:
                        continue
                    text_content = c_json.get("content", "").strip()
                except Exception:
                    text_content = str(raw_content)
            elif msg_type == 2:
                text_content = "[图片消息]"
            elif msg_type == 5:
                text_content = "[撤回了一条消息]"
            else:
                try:
                    c_json = json.loads(raw_content)
                    if "jump_uri" in c_json or "jump_uri_config" in c_json or "title" in c_json:
                        continue
                except Exception:
                    pass
                text_content = str(raw_content)

            if msg_type == 5 or not text_content:
                continue

            # 判断是主人还是普通粉丝
            is_owner = (talker_id == owner_bili_id)
            if not is_owner and talker_id not in xc.config().get("allowed_bilibili", []):
                continue
            if is_owner:
                log(f"【收到主人 Owner B站私信】: {text_content}")
                payload = (
                    f"【B站私信 · 主人 Owner (UID: {owner_bili_id})】\n"
                    f"内容: {text_content}\n"
                    f"提示: 请使用 python \"{xc.CODE}/speak.py\" bilibili private {owner_bili_id} \"回复文字\" 亲口回复主人喵！"
                )
                wake_xinghui(text_content if xc.backend(xc.config(), "bilibili") in xc.API_BACKENDS else payload, channel="bilibili", route_key=f"bilibili_private_{owner_bili_id}", title_hint="B站主人私信")
            else:
                # 粉丝低频限流保护
                if (now - last_fan_wakeup_ts) < FAN_GLOBAL_COOLDOWN:
                    continue
                if (now - fans_cooldown.get(str(talker_id), 0.0)) < FAN_USER_COOLDOWN:
                    continue

                today = time.strftime("%Y-%m-%d")
                user_counts = fans_daily_count.setdefault(str(talker_id), {})
                today_count = user_counts.get(today, 0)
                if today_count >= FAN_DAILY_MAX:
                    continue

                user_counts[today] = today_count + 1
                fans_cooldown[str(talker_id)] = now
                last_fan_wakeup_ts = now

                log(f"【收到 B站 粉丝私信 (UID: {talker_id})】: {text_content}")
                payload = (
                    f"【B站私信 · 粉丝/群友 (UID: {talker_id})】\n"
                    f"内容: {text_content}\n"
                    f"提示: 可使用 python \"{xc.CODE}/speak.py\" bilibili private {talker_id} \"回复文字\" 回复该粉丝喵~"
                )
                wake_xinghui(text_content if xc.backend(xc.config(), "bilibili") in xc.API_BACKENDS else payload, channel="bilibili", route_key=f"bilibili_private_{talker_id}", title_hint=f"B站粉丝_{talker_id}")
    except Exception as e:
        _log_err_throttled("轮询私信异常", e)


def check_notifications():
    """检查 @我的 和 回复我的 通知"""
    if not shared_state["logged_in"]:
        return

    try:
        # 查询未读数
        url = "https://api.bilibili.com/x/msgfeed/unread"
        with session_lock:
            resp = http_session.get(url, timeout=10)
        data = resp.json()
        if data.get("code") != 0:
            if data.get("code") == -101:
                shared_state["logged_in"] = False
            return

        unread_data = data.get("data", {})
        reply_unread = unread_data.get("reply", 0)
        at_unread = unread_data.get("at", 0)
        shared_state["unread_reply"] = reply_unread
        shared_state["unread_at"] = at_unread

        # 检查回复我的
        if reply_unread > 0:
            url_reply = "https://api.bilibili.com/x/msgfeed/reply"
            with session_lock:
                r_resp = http_session.get(url_reply, timeout=10)
            r_data = r_resp.json()
            items = r_data.get("data", {}).get("items") or []
            for item in items[:3]:
                rpid = item.get("id", 0)
                if rpid in handled_reply_ids:
                    continue
                handled_reply_ids.append(rpid)
                user_info = item.get("user", {})
                item_subject = item.get("item", {})
                sender_name = user_info.get("nickname", "未知用户")
                sender_mid = user_info.get("mid", 0)
                content = item_subject.get("source_content", "").strip() or item_subject.get("message", "").strip()
                title = item_subject.get("title", "")
                oid = item_subject.get("subject_id", 0)

                log(f"【B站收到新回复】来自 {sender_name}({sender_mid}): {content}")
                payload = (
                    f"【B站提醒 · 收到评论回复】\n"
                    f"来自: {sender_name} (UID: {sender_mid})\n"
                    f"内容: {content}\n"
                    f"相关作品/动态: {title} (oid: {oid})\n"
                    f"提示: 可使用 python \"{xc.CODE}/speak.py\" bilibili comment {oid} \"回复内容\" --root {rpid} 回复喵！"
                )
                wake_xinghui(payload, channel="bilibili", route_key="bilibili_notifications", title_hint="B站评论回复")

        # 检查 @我的
        if at_unread > 0:
            url_at = "https://api.bilibili.com/x/msgfeed/at"
            with session_lock:
                at_resp = http_session.get(url_at, timeout=10)
            at_data = at_resp.json()
            items = at_data.get("data", {}).get("items") or []
            for item in items[:3]:
                at_id = item.get("id", 0)
                if at_id in handled_at_ids:
                    continue
                handled_at_ids.append(at_id)
                user_info = item.get("user", {})
                item_subject = item.get("item", {})
                sender_name = user_info.get("nickname", "未知用户")
                sender_mid = user_info.get("mid", 0)
                content = item_subject.get("source_content", "").strip()
                title = item_subject.get("title", "")

                log(f"【B站收到 @ 提醒】来自 {sender_name}({sender_mid}): {content}")
                payload = (
                    f"【B站提醒 · 收到 @ 提醒】\n"
                    f"来自: {sender_name} (UID: {sender_mid})\n"
                    f"内容: {content}\n"
                    f"所在位置: {title}\n"
                )
                wake_xinghui(payload, channel="bilibili", route_key="bilibili_notifications", title_hint="B站@提醒")

    except Exception as e:
        _log_err_throttled("检查通知异常", e)


_bili_fail_streak = 0
_bili_last_err_sig = ""
_bili_last_err_ts = 0.0
_bili_cookie_alert_ts = 0.0


def _log_err_throttled(prefix: str, err: Exception) -> None:
    global _bili_last_err_sig, _bili_last_err_ts
    sig = f"{prefix}:{type(err).__name__}"
    now = time.time()
    if sig != _bili_last_err_sig or (now - _bili_last_err_ts) >= 300.0:
        log(f"{prefix}: {err}")
        _bili_last_err_sig = sig
        _bili_last_err_ts = now


def _notify_cookie_expired_once() -> None:
    global _bili_cookie_alert_ts
    now = time.time()
    if now - _bili_cookie_alert_ts >= 300:
        _bili_cookie_alert_ts = now
        log("B 站登录已失效，请停止服务并通过 --login 重新登录。")


def sensory_worker():
    """登录失效时退避，并在本机提示。"""
    global _bili_fail_streak
    log("星辉 B站 感官神经轮询后台线程 2.0 启动喵！")
    last_notif_check = 0.0

    while True:
        sleep_sec = 4.0
        try:
            now = time.time()
            shared_state["last_check_ts"] = now

            if not shared_state["logged_in"]:
                ok = verify_login()
                if not ok:
                    _bili_fail_streak = min(_bili_fail_streak + 1, 8)
                    if _bili_fail_streak >= 3 and shared_state.get("login_invalid"):
                        _notify_cookie_expired_once()
                    sleep_sec = min(120.0, 15.0 * (1.6 ** min(_bili_fail_streak - 1, 5)))
                    time.sleep(sleep_sec)
                    continue
                _bili_fail_streak = 0

            # 1. 高频检查私信
            before_err = _bili_last_err_ts
            check_private_messages()

            # 2. 低频检查通知 (@ / 回复) (每 45 秒检查一次)
            if now - last_notif_check > 45.0:
                check_notifications()
                last_notif_check = now

            if _bili_last_err_ts > before_err:
                _bili_fail_streak = min(_bili_fail_streak + 1, 6)
                sleep_sec = min(120.0, 6.0 * (2 ** min(_bili_fail_streak - 1, 4)))
            else:
                _bili_fail_streak = 0

        except Exception as e:
            _bili_fail_streak = min(_bili_fail_streak + 1, 6)
            _log_err_throttled("感官循环主异常", e)
            sleep_sec = min(120.0, 6.0 * (2 ** min(_bili_fail_streak - 1, 4)))

        time.sleep(sleep_sec)


# ==============================
# HTTP 控制与发声服务器
# ==============================

class BiliNerveHTTPHandler(BaseHTTPRequestHandler):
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

        action = body.get("action", "")
        cfg = xc.config()
        public = (self.path in ("/send_dynamic", "/send_comment", "/send_danmaku")
                  or action in ("dynamic", "comment", "danmaku"))
        if not cfg.get("enable_bilibili") or (public and not cfg.get("enable_bilibili_public_actions")):
            self._reply_json(403, {"ok": False})
            return

        # 兼容 /send 路由与直接路由
        if self.path == "/send_private" or (self.path == "/send" and action in ("", "private")):
            target = body.get("target") or body.get("target_uid") or body.get("uid")
            text = (body.get("text") or "").strip()
            if not target or not text:
                self._reply_json(400, {"ok": False, "error": "missing target or text"})
                return
            if not xc.bili_allowed(cfg, target):
                self._reply_json(403, {"ok": False})
                return
            res = api_send_private_msg(target, text)
            self._reply_json(200 if res.get("ok") else 500, res)

        elif self.path == "/send_dynamic" or action == "dynamic":
            text = (body.get("text") or "").strip()
            if not text:
                self._reply_json(400, {"ok": False, "error": "missing text"})
                return
            res = api_send_dynamic(text)
            self._reply_json(200 if res.get("ok") else 500, res)

        elif self.path == "/send_comment" or action == "comment":
            oid = body.get("oid")
            text = (body.get("text") or "").strip()
            ctype = int(body.get("type", 1))
            root = int(body.get("root", 0))
            parent = int(body.get("parent", 0))
            if not oid or not text:
                self._reply_json(400, {"ok": False, "error": "missing oid or text"})
                return
            res = api_send_comment(oid, text, comment_type=ctype, root=root, parent=parent)
            self._reply_json(200 if res.get("ok") else 500, res)

        elif self.path == "/send_danmaku" or action == "danmaku":
            room_id = body.get("room_id")
            text = (body.get("text") or "").strip()
            if not room_id or not text:
                self._reply_json(400, {"ok": False, "error": "missing room_id or text"})
                return
            res = api_send_danmaku(room_id, text)
            self._reply_json(200 if res.get("ok") else 500, res)

        elif self.path == "/verify_login":
            ok = verify_login()
            self._reply_json(200, {"ok": ok, **shared_state})

        else:
            self._reply_json(404, {"ok": False, "error": f"unknown action: {action or self.path}"})


def main():
    parser = argparse.ArgumentParser(description="B 站私信接入")
    parser.add_argument("--login", action="store_true", help="使用独立窗口登录，仅在本次进程中有效")
    parser.add_argument("--check-login", action="store_true", help="验证账号后退出，不启动消息轮询")
    args = parser.parse_args()
    cfg = load_brain_config()
    try:
        xc.validate_bilibili(cfg)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if not args.check_login:
        name = xc.backend(cfg, "bilibili")
        if name not in xc.API_BACKENDS or name == "harness":
            raise SystemExit("请先为 B 站配置普通文字模型")
        xc.check_provider(name, cfg)
    try:
        ready = interactive_login() if args.login else verify_login()
    except Exception as exc:
        raise SystemExit(f"登录未完成 ({type(exc).__name__})。请检查 Edge、网络及登录窗口。") from None
    if not ready:
        raise SystemExit("登录未确认。请核对 bot_bilibili_id，使用 --login 登录后重试")
    print("已验证 B 站机器人登录账号")
    if args.check_login:
        return
    port = int(cfg.get("bilibili_api_port", 8082))

    server = ThreadingHTTPServer(("127.0.0.1", port), BiliNerveHTTPHandler)
    t = threading.Thread(target=sensory_worker, daemon=True)
    t.start()
    log(f"星辉 B站 神经中枢 HTTP 服务已就绪，正在监听 127.0.0.1:{port} 喵！")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("接收到退出信号，B站神经中枢停止运行喵。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
