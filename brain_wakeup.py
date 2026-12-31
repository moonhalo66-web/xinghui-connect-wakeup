# -*- coding: utf-8 -*-
r"""
星辉真身神经唤醒与断网暂存模块 (Pure Neural Relay + Offline Queue)
- 绝不包含任何台词模板、关键词匹配或假冒回复逻辑！
- 唯一职责：
  1. 当云端算力链路 (Google / 梯子) 与 Antigravity 语言服务器同时就绪时，
     毫秒级将 QQ / 抖音真实消息原样注入星辉本体会话 (active_brain.json -> conversation_id)；
  2. 当主人刚开机忘记连 Wi-Fi、忘记开梯子、或还没打开 Antigravity 窗口时，
     自动将消息安全落盘至 `data/pending_wakeups.jsonl` 绝不丢件，并在恢复连通瞬间由守护进程全自动补发唤醒！
"""
from __future__ import annotations

import xh_config as xc

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from shared_memory import bridge as shared_memory
from xinghui_io import pending_batch, state_lock
from filelock import Timeout as FileLockTimeout

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE_DIR = str(xc.ROOT)
DATA_DIR = os.path.join(BASE_DIR, "data")
TEAM_ROOM_DIR = os.path.join(BASE_DIR, "team_room")
ACTIVE_BRAIN_FILE = os.path.join(BASE_DIR, "active_brain.json")
PENDING_QUEUE_FILE = os.path.join(DATA_DIR, "pending_wakeups.jsonl")
DEFAULT_LS_EXE = ""
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

if TEAM_ROOM_DIR not in sys.path:
    sys.path.insert(0, TEAM_ROOM_DIR)

_env_lock = threading.Lock()
_counter_lock = threading.Lock()
_cached_ls_env: dict[str, str] = {}
_last_offline_notice_ts: float = 0.0
_last_google_ok_ts: float = 0.0
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# ── 接管模式：QQ 频道临时改投本机 DeepSeek Harness ──────────────────────
# 由 data/brain_switch.json 的 target 决定：dsh = 交给 DSH；antigravity = 原样交给星辉本体。
# 只影响把 default channel 设成 qq 的进程（xinghui_qq_bot.py），B站/抖音进程不受影响。
BRAIN_SWITCH_FILE = os.path.join(DATA_DIR, "brain_switch.json")
_default_channel = ""


def set_default_channel(channel: str) -> None:
    """设置本进程 wake_xinghui 的默认频道；qq_bot 进程启动时设为 'qq'。"""
    global _default_channel
    _default_channel = (channel or "").strip().lower()


def get_default_channel() -> str:
    return _default_channel


def _brain_mode() -> str:
    return xc.backend(load_brain_config())


def load_brain_config() -> dict:
    return xc.config(required=True)


def check_domestic_net(timeout: float = 2.5) -> bool:
    """检测国内基础网络 (Wi-Fi/宽带) 是否连通，直连阿里/腾讯/114 多端口（免 DNS、防单端口偶发抖动误判）。"""
    probes = (
        ("223.5.5.5", 443),
        ("1.12.12.12", 443),
        ("114.114.114.114", 53),
        ("223.6.6.6", 53),
    )
    for host, port in probes:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            if s.connect_ex((host, port)) == 0:
                return True
        except Exception:
            pass
        finally:
            try:
                s.close()
            except Exception:
                pass
    return False


def is_google_cloud_reachable(timeout: float = 4.0) -> bool:
    """检测当前电脑是否已开启梯子且能真实连通 Google 云端 (带 30 秒健康缓存与防抖重试)。"""
    global _last_google_ok_ts
    now = time.time()
    if now - _last_google_ok_ts < 30.0:
        return True

    # 优先检测 gstatic.com (CDN 响应极快，不易因重定向或握手抖动超时)
    test_urls = [
        "https://www.gstatic.com/generate_204",
        "https://www.google.com/generate_204",
    ]
    for url in test_urls:
        for opener in (urllib.request.urlopen, _DIRECT_OPENER.open):
            try:
                with opener(url, timeout=timeout) as resp:
                    if resp.status in (200, 204):
                        _last_google_ok_ts = time.time()
                        return True
            except Exception:
                pass
    return False


def _notify_owner_link_status_throttled(reason_text: str):
    """当梯子未开或 Antigravity 未开导致消息进入待办队列时，最多每 5 分钟向主人发一次纯硬件链路状态提示。"""
    global _last_offline_notice_ts
    now = time.time()
    if now - _last_offline_notice_ts < 300:
        return
    _last_offline_notice_ts = now

    cfg = load_brain_config()
    owner_qq = cfg.get("owner_qq")
    onebot_api = xc.onebot_url(cfg)
    if not owner_qq:
        return
    try:
        body = json.dumps({
            "message_type": "private",
            "user_id": int(owner_qq),
            "message": [{"type": "text", "data": {"text": f"[星辉神经链路状态提示] {reason_text}"}}],
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{onebot_api}/send_msg",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json; charset=utf-8", **xc.onebot_headers()},
        )
        _DIRECT_OPENER.open(req, timeout=4).read()
    except Exception:
        pass


def _pending_channel(record: dict) -> str:
    """优先保留显式频道。旧数据只识别 QQ 专用的数字私聊、群聊路由。"""
    channel = str(record.get("channel") or "").strip().lower()
    if not channel and re.fullmatch(r"(?:private|group)_[0-9]+", str(record.get("route_key") or "")):
        return "qq"
    return channel


def enqueue_pending_wakeup(payload: str, reason: str, route_key: str | None = None, title_hint: str = "", channel: str = "", source_ids=()):
    os.makedirs(DATA_DIR, exist_ok=True)
    record = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "reason": reason,
        "route_key": route_key,
        "title_hint": title_hint,
        "payload": payload,
        "source_ids": list(source_ids),
        "bot": xc.config().get("bot_qq"),
        "channel": str(channel or "").strip().lower(),
    }
    with state_lock(PENDING_QUEUE_FILE):
        with open(PENDING_QUEUE_FILE, "a+b") as f:
            if f.tell():
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    f.write(b"\n")
            f.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
    print(f"[断网/未开梯子安全暂存] 原因={reason}，路由={route_key or 'master'}，消息已存入待办队列 pending_wakeups.jsonl")


def _build_agentapi_env(force_rediscover: bool = False) -> dict[str, str]:
    with _env_lock:
        env = os.environ.copy()
        env.pop("ANTIGRAVITY_CONVERSATION_ID", None)
        env.pop("ANTIGRAVITY_SOURCE_METADATA", None)
        env.pop("ANTIGRAVITY_TRAJECTORY_ID", None)

        if force_rediscover:
            _cached_ls_env.clear()
            env.pop("ANTIGRAVITY_LS_ADDRESS", None)
            env.pop("ANTIGRAVITY_CSRF_TOKEN", None)
            env.pop("ANTIGRAVITY_LS_VERSION", None)

        if not force_rediscover and _cached_ls_env:
            env.update(_cached_ls_env)
            return env

        if not force_rediscover and env.get("ANTIGRAVITY_LS_ADDRESS") and env.get("ANTIGRAVITY_CSRF_TOKEN"):
            _cached_ls_env.update({
                "ANTIGRAVITY_LS_ADDRESS": env["ANTIGRAVITY_LS_ADDRESS"],
                "ANTIGRAVITY_CSRF_TOKEN": env["ANTIGRAVITY_CSRF_TOKEN"],
                "ANTIGRAVITY_LS_VERSION": env.get("ANTIGRAVITY_LS_VERSION", "0.0.0"),
            })
            return env

        try:
            import importlib
            import antigravity_env
            if force_rediscover:
                antigravity_env = importlib.reload(antigravity_env)
            found = antigravity_env.discover(verbose=False)
            if found:
                _cached_ls_env.clear()
                _cached_ls_env.update(found)
                env.update(found)
        except Exception as exc:
            print(f"[神经桥警告] 动态发现 Antigravity LS 失败: {exc}")

        return env


SESSION_COUNTER_FILE = os.path.join(DATA_DIR, "session_counter.json")


def _get_and_inc_msg_count(cid: str) -> int:
    with _counter_lock:
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            data = {}
            if os.path.exists(SESSION_COUNTER_FILE):
                try:
                    with open(SESSION_COUNTER_FILE, "r", encoding="utf-8") as f:
                        data = json.load(f)
                except Exception:
                    data = {}
            cnt = data.get(cid, 0) + 1
            data[cid] = cnt
            with open(SESSION_COUNTER_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            return cnt
        except Exception:
            return 1


def _get_msg_count(cid: str) -> int:
    try:
        if os.path.exists(SESSION_COUNTER_FILE):
            with open(SESSION_COUNTER_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            return int(data.get(cid, 0))
    except Exception:
        pass
    return 0


def get_existing_conversation_id(route_key: str | None = None) -> str:
    """只读查询已登记的会话 ID（绝不触发新建会话或轮换，供实时状态检测使用）。"""
    cfg = load_brain_config()
    master_cid = str(cfg.get("master_conversation_id") or cfg.get("conversation_id") or "").strip()
    owner_qq = str(cfg.get("owner_qq", ""))
    if not route_key or route_key in ("master", "ide", f"private_{owner_qq}"):
        return master_cid
    sessions = cfg.get("sessions") or {}
    return str(sessions.get(route_key) or "").strip()


def get_conversation_run_state(cid: str, timeout: float = 1.8) -> str | None:
    """极速只读查询 Antigravity 会话当前运行态 (RUN_STATE_RUNNING / RUN_STATE_IDLE / RUN_STATE_CANCELLING)。
    直接走本机回环 HTTP+JSON，毫秒级返回；不可达或异常时返回 None。
    """
    cid = (cid or "").strip()
    if not cid:
        return None
    for attempt in range(2):
        env = _build_agentapi_env(force_rediscover=(attempt == 1))
        addr = (env.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
        csrf = (env.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
        if not addr or not csrf:
            continue
        base_url = addr if addr.startswith(("http://", "https://")) else f"http://{addr}"
        url = f"{base_url.rstrip('/')}/product.v1.ConversationService/GetConversation"
        body = json.dumps({"conversationId": cid}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf,
            },
        )
        try:
            with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else {}
            state = data.get("state") if isinstance(data, dict) else None
            if isinstance(state, dict) and state.get("runState"):
                return str(state["runState"])
            return None
        except Exception:
            continue
    return None


def resolve_conversation_id(route_key: str | None = None, title_hint: str = "", force_rotate: bool = False) -> str:
    """根据路由标识（例如 group_200000002, private_100000001）获取对应独立会话 ID。
    若该群/端尚未创建专属独立会话，或群聊分身达到自动轮换阈值（默认 100 轮），自动新建轻量会话并登记。
    """
    cfg = load_brain_config()
    master_cid = cfg.get("master_conversation_id") or cfg.get("conversation_id", "").strip()

    # 无路由标识、或是主控会话/主人私聊时，直通 IDE 母体会话（绝不自动轮换）
    owner_qq = str(cfg.get("owner_qq", ""))
    if not route_key or route_key in ("master", "ide", f"private_{owner_qq}"):
        return master_cid

    sessions = cfg.get("sessions") or {}
    # 群聊与日常定时分身自动轮换阈值（默认 80 轮或 transcript 超过 1.5MB），防止超长会话滚雪球式消耗额度
    rotate_limit = int(cfg.get("group_session_rotate_turns", 80))
    max_transcript_bytes = int(cfg.get("group_session_max_bytes", 1500000))
    rotated_from_cid = ""
    if route_key in sessions and sessions[route_key]:
        existing_cid = sessions[route_key]
        is_rotatable = (
            route_key.startswith("group_")
            or route_key == "daily_routine"
            or (route_key.startswith("private_") and route_key != f"private_{owner_qq}")
        )
        if is_rotatable:
            msg_cnt = _get_msg_count(existing_cid)
            tpath = os.path.join(
                os.path.expanduser("~"), ".gemini", "antigravity", "brain",
                existing_cid, ".system_generated", "logs", "transcript.jsonl",
            )
            tsize = os.path.getsize(tpath) if os.path.exists(tpath) else 0
            if force_rotate or (rotate_limit > 0 and msg_cnt >= rotate_limit) or (max_transcript_bytes > 0 and tsize >= max_transcript_bytes):
                if not force_rotate:
                    try:
                        import auto_compact as _ac_guard
                        safe_ok, safe_reason = _ac_guard.check_background_work_safety(route_key)
                        if not safe_ok:
                            print(f"[会话轮换延迟] 分身 {route_key} ({existing_cid[:8]}...) {safe_reason}")
                            return existing_cid
                        _env_chk = _build_agentapi_env()
                        if _env_chk.get("ANTIGRAVITY_LS_ADDRESS") and not _ac_guard.is_conversation_idle(existing_cid, _env_chk):
                            print(f"[会话轮换延迟] 分身 {route_key} ({existing_cid[:8]}...) 仍在运行中，推迟轮换以防截断画图/长任务")
                            return existing_cid
                    except Exception:
                        pass
                rotated_from_cid = existing_cid
                print(
                    f"[会话轻量化轮换] 分身 {route_key} ({existing_cid[:8]}...) 已达阈值 "
                    f"(turns={msg_cnt}/{rotate_limit}, size={tsize//1024}KB/{max_transcript_bytes//1024}KB)，自动开启清爽新会话并衔接近期脉络"
                )
            else:
                return existing_cid
        else:
            return existing_cid

    # 首次收到该群/端的消息，自动创建专属隔离会话
    env = _build_agentapi_env()
    ls_exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE") or DEFAULT_LS_EXE
    title = f"{cfg.get('bot_name', '助手')}·{title_hint or route_key}"
    owner_qq_val = cfg.get("owner_qq", 0)
    # 分身轮换防断片：0-Token 提取旧会话近期脉络（群聊自动融合 group_corpus 完整流水）+ 当前情绪快照
    continuity_block = ""
    if rotated_from_cid:
        try:
            import auto_compact as _ac
            _digest = _ac.extract_recent_digest(
                rotated_from_cid,
                max_events=18,
                max_chars=3200,
                route_key=str(route_key),
                owner_qq=int(owner_qq_val),
            )
            _emo_line = ""
            try:
                import life_rhythm as _lr
                _snap = _lr.get_emotion_snapshot()
                _emo_line = (
                    f"切换时心境：心情 {_snap['mood']}/100（{_snap['mood_label']}） | "
                    f"兴致 {_snap['arousal']}（{_snap['arousal_label']}） | 不安 {_snap['anxiety']}\n"
                )
            except Exception:
                pass
            if _digest:
                continuity_block = (
                    f"\n【上一轮会话衔接摘要（防断片，请自然延续刚才的氛围与话题，勿生硬复述）】\n"
                    f"{_emo_line}{_digest}\n"
                )
        except Exception:
            pass
    init_prompt = xc.agent_context(route_key) + continuity_block + "等待新消息。"
    try:
        try:
            import quota_guard as _qg
            default_model = _qg.select_model_for_route(str(route_key), cfg)
        except Exception:
            group_models = cfg.get("group_models") if isinstance(cfg.get("group_models"), dict) else {}
            if route_key in group_models and str(group_models.get(route_key) or "").strip():
                default_model = str(group_models.get(route_key)).strip()
            elif route_key.startswith("video_"):
                default_model = str(cfg.get("video_model") or "").strip()
            elif route_key == "daily_routine":
                default_model = str(cfg.get("daily_routine_model") or "").strip()
            else:
                default_model = str(cfg.get("default_group_model") or "").strip()
        cmd = [ls_exe, "agentapi", "new-conversation", f"--title={title}"]
        if default_model:
            cmd.append(f"--model={default_model}")
        cmd.append(init_prompt)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        rout = ((proc.stdout or "") + (proc.stderr or "")).strip()
        new_cid = ""
        try:
            rjson = json.loads(rout)
            new_cid = rjson.get("response", {}).get("newConversation", {}).get("conversationId", "")
        except Exception:
            pass
        if not new_cid:
            import re as _re
            m = _re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", rout)
            if m:
                new_cid = m.group(0)

        if proc.returncode == 0 and new_cid:
            with _counter_lock:
                latest_cfg = load_brain_config()
                if "sessions" not in latest_cfg or not isinstance(latest_cfg["sessions"], dict):
                    latest_cfg["sessions"] = {}
                latest_cfg["sessions"][route_key] = new_cid
                tmp_path = f"{ACTIVE_BRAIN_FILE}.{os.getpid()}.tmp"
                with open(tmp_path, "w", encoding="utf-8") as wf:
                    json.dump(latest_cfg, wf, ensure_ascii=False, indent=2)
                os.replace(tmp_path, ACTIVE_BRAIN_FILE)
            print(f"[专属会话创建成功] 路由 {route_key} -> {new_cid} (标题: {title})")
            return new_cid
        else:
            print(f"[专属会话创建返回异常] code={proc.returncode}, out={rout[:120]}")
    except Exception as exc:
        print(f"[创建专属会话异常] {exc}")

    # 严格物理隔离：群聊与非主人私聊绝不允许回退到 master_cid，防止串台乱回！
    return ""


def _deliver_to_agentapi(cid: str, message_payload: str, timeout: int = 20, route_key: str | None = None, memory_query: str = "") -> tuple[bool, str]:
    ls_exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE") or DEFAULT_LS_EXE
    if not os.path.exists(ls_exe):
        return False, f"未找到 {ls_exe}"

    ticket=None
    cfg=load_brain_config()
    route=route_key or ('private_'+str(cfg.get('owner_qq') or ''))
    try:
        is_owner_route = route in ('private_'+str(cfg.get('owner_qq') or ''), 'master')
        context,ticket=shared_memory.prepare(route,cid,memory_query,is_owner_route)
        message_payload+=context
    except Exception as exc:print(f"[共享记忆降级] {type(exc).__name__}")

    for attempt in range(2):
        env = _build_agentapi_env(force_rediscover=(attempt == 1))
        if not env.get("ANTIGRAVITY_LS_ADDRESS"):
            continue

        msg_count = _get_and_inc_msg_count(cid)

        try:
            proc = subprocess.run(
                [ls_exe, "agentapi", "send-message", cid, message_payload],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL,
                env=env,
            )
            out = ((proc.stdout or "") + (proc.stderr or "")).strip()
            if proc.returncode == 0:
                print(f"[神经传导成功] 已直接唤醒星辉本体 ({cid[:8]}... 计数={msg_count})")
                return True, out
            print(f"[神经传导重试 {attempt + 1}] exit={proc.returncode}: {out[:160]}")
        except subprocess.TimeoutExpired:
            # send-message 已将请求推入语言服务器，超时不应二次重发同一消息（防群聊重复回话）
            print(f"[神经传导已投递·等待返回超时] 会话 {cid[:8]}... 已接收消息，跳过重复投递以防复读")
            return True, "delivered_timeout_no_retry"
        except Exception as exc:
            print(f"[神经传导异常 {attempt + 1}] {exc}")
    return False, "Antigravity 语言服务器未运行或不可达"


def wake_xinghui(
    message_payload: str,
    route_key: str | None = None,
    title_hint: str = "",
    timeout: int = 30,
    memory_query: str = "",
    channel: str | None = None,
    source_ids=(),
) -> tuple[bool, str]:
    """将外部实时消息极速定向直送对应会话；若大脑未就绪则安全入队暂存。"""
    ch = (channel or _default_channel or "").strip().lower()
    cfg = load_brain_config()

    backend_name = xc.backend(cfg, ch)
    if backend_name in xc.API_BACKENDS:
        import openai_brain_adapter as api
        try:
            return api.deliver(message_payload, route_key or "", channel=ch,
                               source_ids=source_ids, memory_query=memory_query, timeout=timeout,
                               backend_hint=backend_name, title_hint=title_hint)
        except api.Retryable:
            if ch == "qq" and source_ids:
                from gateway_queue import enqueue
                enqueue(cfg, route_key, list(source_ids), message_payload, delayed=True)
                return False, "模型暂不可用，已进入本地重试队列"
            return False, "模型暂不可用"
        except Exception as exc:
            return False, f"投递失败 ({type(exc).__name__})"

    if backend_name == "dsh" and ch != "qq":
        return False, "Harness 仅配置为 QQ 接管，不转发其他平台"
    if backend_name not in xc.BRIDGE_BACKENDS:
        return False, "未知后端，未投递"
    message_payload = (xc.persona() + "\n" if backend_name == "antigravity" else "") + message_payload
    # 0. 接管模式：QQ 频道改投本机 DSH 会话（B站 / 抖音 / 日常 等其它频道完全不受影响）
    if ch == "qq" and backend_name == "dsh":
        try:
            import dsh_brain
            ok, detail = dsh_brain.deliver(
                message_payload,
                route_key=route_key,
                title_hint=title_hint,
                memory_query=memory_query,
            )
        except Exception as exc:
            ok, detail = False, f"DSH 接管桥异常: {exc}"
        if ok:
            print(f"[DSH 接管投递] 路由={route_key or 'master'} | {detail}")
            return True, detail
        enqueue_pending_wakeup(
            message_payload, "dsh_bridge_unreachable", route_key=route_key, title_hint=title_hint, channel="qq", source_ids=source_ids
        )
        return False, detail

    cfg = load_brain_config()
    cid = resolve_conversation_id(route_key, title_hint=title_hint)
    if not cid:
        enqueue_pending_wakeup(message_payload, "session_create_retry", route_key=route_key, title_hint=title_hint, channel=ch, source_ids=source_ids)
        return False, "专属隔离会话暂未创建成功，已安全暂存队列稍后重试（绝不串台）"

    # 1. 优先极速直投对应专属会话 (0.1 秒级)，物理隔离互不干扰
    ok, detail = _deliver_to_agentapi(cid, message_payload, timeout=timeout,route_key=route_key,memory_query=memory_query)
    if ok:
        return True, detail

    # 2. 投递未成功时，再分治判断是没开梯子还是 IDE 没开，并安全落盘暂存
    if not is_google_cloud_reachable(timeout=4.0):
        enqueue_pending_wakeup(message_payload, "google_proxy_unreachable", route_key=route_key, title_hint=title_hint, channel=ch, source_ids=source_ids)
        if "主人 Owner" in message_payload or str(cfg.get("owner_qq", "")) in message_payload:
            _notify_owner_link_status_throttled(
                "检测到电脑当前未开启代理梯子（Google 云端算力未连通），主人刚刚发来的消息已安全存入本地待办队列，梯子连通后星辉真身会自动补回~"
            )
        return False, "梯子未开启，已安全暂存队列"

    # 检查 Antigravity 是否真正在运行
    import antigravity_env
    is_alive = getattr(antigravity_env, "is_antigravity_alive", lambda: False)()
    has_ls = bool(antigravity_env.discover(verbose=False)) or is_alive

    enqueue_pending_wakeup(message_payload, "antigravity_not_running" if not has_ls else "busy_queued", route_key=route_key, title_hint=title_hint, channel=ch, source_ids=source_ids)
    if "主人 Owner" in message_payload or str(cfg.get("owner_qq", "")) in message_payload:
        if not has_ls:
            _notify_owner_link_status_throttled(
                "检测到电脑当前未打开 Antigravity 窗口（星辉本体休眠中），主人刚刚发来的消息已安全存入本地待办队列，打开窗口后星辉真身会自动补回~"
            )
    return False, detail


def _eligible(record):
    if _pending_channel(record) != "qq":
        return True
    from task_guard import is_message_recalled
    from openai_brain_adapter import destination
    cfg = xc.config(required=True)
    if record.get("bot") != cfg["bot_qq"] or any(map(is_message_recalled, record.get("source_ids", []))):
        return False
    try:
        destination(record.get("route_key") or "", cfg, "qq")
    except ValueError:
        return False
    return True


def _flush_pending_via_dsh() -> int:
    """补发接管期间因 DSH 桥短暂不可达而暂存的 QQ 消息（不依赖梯子/Antigravity）。"""
    if not os.path.exists(PENDING_QUEUE_FILE):
        return 0
    with pending_batch(PENDING_QUEUE_FILE) as (records, delivered):
        target = [r for r in records if _pending_channel(r) == "qq" and r.get("reason") == "dsh_bridge_unreachable"]
        if not target:
            return 0

        try:
            import dsh_brain
        except Exception as exc:
            print(f"[DSH 补发跳过] 模块不可用: {exc}")
            return 0

        grouped: dict[tuple[str | None, str], list[dict]] = {}
        for rec in target:
            if not _eligible(rec):
                delivered.append(rec)
                continue
            grouped.setdefault((rec.get("route_key"), rec.get("title_hint") or ""), []).append(rec)

        sent = 0
        for (rk, th), recs in grouped.items():
            if _brain_mode() != "dsh":
                continue
            parts = [
                f"【QQ 暂存消息补发 · 共 {len(recs)} 条】\n"
                f"说明：刚才 DSH 接管桥短暂不可达，现在已恢复，请依次查看并自然补回（不需要回的保持静默）："
            ]
            for idx, rec in enumerate(recs, 1):
                parts.append(f"\n--- [暂存 #{idx} | 时间: {rec.get('ts')}] ---\n{rec.get('payload')}")
            try:
                ok, _ = dsh_brain.deliver("\n".join(parts), route_key=rk, title_hint=th)
            except Exception:
                ok = False
            if ok:
                sent += len(recs)
                delivered.extend(recs)
        if sent:
            print(f"[DSH 补发] 已向接管会话补发 {sent} 条暂存 QQ 消息")
        return sent


def flush_pending_wakeups() -> int:
    """网络/大脑恢复时按频道隔离补发离线暂存消息。"""
    try:
        if not os.path.getsize(PENDING_QUEUE_FILE):
            return 0
    except FileNotFoundError:
        return 0
    try:
        # 补发者之间互斥，写入方只需取得短暂的数据锁。
        with state_lock(PENDING_QUEUE_FILE + ".flush", timeout=0):
            return _flush_pending_locked()
    except FileLockTimeout:
        return 0


def _flush_pending_locked() -> int:
    dsh_sent = 0
    if _brain_mode() == "dsh":
        try:
            dsh_sent = _flush_pending_via_dsh()
        except Exception as exc:
            print(f"[DSH 补发异常] {exc}")

    if not os.path.exists(PENDING_QUEUE_FILE):
        return dsh_sent
    try:
        if os.path.getsize(PENDING_QUEUE_FILE) == 0:
            return dsh_sent
    except Exception:
        return dsh_sent

    if _brain_mode() != "antigravity" or not is_google_cloud_reachable():
        return dsh_sent

    with pending_batch(PENDING_QUEUE_FILE) as (records, delivered):
        grouped: dict[tuple[str | None, str], list[dict]] = {}
        dsh_mode = _brain_mode() == "dsh"
        for rec in records:
            if rec.get("reason") == "dsh_bridge_unreachable":
                continue
            # 接管模式下，QQ 频道的暂存消息归 DSH 管，绝不能再转给 Antigravity
            if dsh_mode and _pending_channel(rec) == "qq":
                continue
            if not _eligible(rec):
                delivered.append(rec)
                continue
            rk = rec.get("route_key")
            th = rec.get("title_hint") or ""
            grouped.setdefault((rk, th), []).append(rec)

        sent_count = 0
        for (rk, th), recs in grouped.items():
            target_cid = resolve_conversation_id(rk, title_hint=th)
            if not target_cid:
                continue
            combined_parts = [
                f"【星辉离线/未开梯子期间暂存消息补发 · 共 {len(recs)} 条】\n"
                f"说明：刚才电脑处于未开梯子或未打开 Antigravity 状态，现网络与大脑已恢复连通，请星辉本体依次查看并补回："
            ]
            for idx, rec in enumerate(recs, 1):
                combined_parts.append(f"\n--- [暂存 #{idx} | 时间: {rec.get('ts')}] ---\n{rec.get('payload')}")

            # 解析会话可能耗时，期间接管状态变化时留到下次按新路由发送。
            if any(_pending_channel(rec) == "qq" for rec in recs) and _brain_mode() == "dsh":
                continue
            ok, _ = _deliver_to_agentapi(target_cid, "\n".join(combined_parts), timeout=25,route_key=rk)
            if ok:
                sent_count += len(recs)
                delivered.extend(recs)
        if sent_count > 0:
            print(f"[待办队列清空] 已按专属会话隔离补发 {sent_count} 条暂存消息！")
        return sent_count + dsh_sent
