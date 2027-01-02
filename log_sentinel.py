# -*- coding: utf-8 -*-
"""
0-Token Local Log Sentinel & Auto-Healing Watcher (log_sentinel.py)

Monitors configured runtime logs by incremental byte offset (0-token idle),
filters chat content & known benign noise, deduplicates incidents by fingerprint
with 30-min cooldown & hourly rate-limit circuit breaker, dispatches real errors
to an autonomous healer session (e.g. gemini-4-neon-medium), and falls back to
notifying the configured owner QQ via speak.py if unfixable or recurring.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import xh_config as xc

BASE_DIR = str(xc.ROOT)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
POLL_INTERVAL_SEC = 15.0
SIG_COOLDOWN_SEC = 1800.0
MAX_HEALS_PER_HOUR = 3
BURST_WINDOW_SEC = 300.0
BURST_THRESHOLD = 5

_NOISE_PATTERNS = (
    "[群聊静默旁观",
    "[QQ听觉神经] 捕获",
    "[任务锁激活]",
    "[任务锁释放]",
    "[神经传导成功]",
    "[插话槽兜底补推]",
    "[思考中插话槽]",
    "[libprotobuf ERROR",
    "二维码解码URL",
    "已激活 Windows 锁屏离席常驻模式",
    "[星辉亲口发送",
)

_CRITICAL_RE = re.compile(
    r"(Traceback \(most recent call last\):"
    r"|\b(?:SyntaxError|NameError|TypeError|AttributeError|KeyError|ImportError|ModuleNotFoundError|"
    r"ValueError|RuntimeError|ZeroDivisionError|IndentationError|PermissionError|sqlite3\.\w+Error):"
    r"|\[(?:任务回补异常|共享记忆同步|神经传导失败|唤醒失败|数据库异常|自动压缩失败|蒸馏异常|MemoryV2异常|守护异常|发声失败)\]"
    r"|\b(?:FATAL|CRITICAL|UnhandledPromiseRejection|EADDRINUSE)\b)"
)

_BURST_RE = re.compile(
    r"(\[OneBot API异常\]|\[QQ图片直连下载重试\]|ConnectTimeout|ReadTimeout|ConnectionRefusedError)"
)


def _state_path() -> Path:
    return xc.DATA / "log_sentinel_state.json"


def _self_log_path() -> Path:
    return xc.DATA / "log_sentinel.log"


def _watch_logs() -> list[str]:
    return [
        str(xc.DATA / "qq_nerve.log"),
        str(xc.DATA / "guardian.log"),
        str(xc.DATA / "napcat_daemon.log"),
    ]


def _healer_model() -> str:
    return str(os.getenv("LOG_SENTINEL_MODEL") or xc.config().get("sentinel_model") or "gemini-4-neon-medium").strip()


def _owner_qq() -> str:
    val = xc.config().get("owner_qq")
    return str(val) if val else ""


def _log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    try:
        xc.DATA.mkdir(parents=True, exist_ok=True)
        with open(_self_log_path(), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        print(line, flush=True)
    except Exception:
        pass


def _load_state() -> dict:
    p = _state_path()
    try:
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"offsets": {}, "signatures": {}, "bursts": {}, "heal_timestamps": [], "history": []}


def _save_state(st: dict) -> None:
    xc.DATA.mkdir(parents=True, exist_ok=True)
    st["history"] = (st.get("history") or [])[-60:]
    p = _state_path()
    tmp = p.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _is_noise_line(line: str) -> bool:
    s = line.strip()
    return (not s) or any(tok in s for tok in _NOISE_PATTERNS)


def _normalize_sig(log_name: str, core_line: str) -> str:
    norm = re.sub(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?\b", "", core_line)
    norm = re.sub(r"\b\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\b", "", norm)
    norm = re.sub(r"\b\d{3,}\b", "<N>", norm)
    norm = re.sub(r"0x[0-9a-fA-F]+", "<HEX>", norm)
    norm = re.sub(r"\s+", " ", norm).strip()[:160]
    return hashlib.sha1(f"{log_name}|{norm}".encode("utf-8", errors="ignore")).hexdigest()[:12]


def extract_incidents_from_lines(log_path: str, lines: list[str], state: dict, now: float | None = None) -> list[dict]:
    now_ts = now if now is not None else time.time()
    log_name = os.path.basename(log_path)
    incidents: list[dict] = []
    bursts = state.setdefault("bursts", {})

    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        if _is_noise_line(ln):
            i += 1
            continue
        if _CRITICAL_RE.search(ln):
            start = max(0, i - 2)
            end = min(n, i + 1)
            core_line = ln.strip()
            if "Traceback (most recent call last):" in ln:
                j = i + 1
                while j < min(n, i + 18):
                    nxt = lines[j]
                    end = j + 1
                    if nxt.strip() and not nxt.startswith((" ", "\t")) and ":" in nxt:
                        core_line = nxt.strip()
                        j += 1
                        break
                    j += 1
                i = max(i + 1, j)
            else:
                i += 1
            snippet = "\n".join(x.rstrip() for x in lines[start:end])[-1800:]
            sig = _normalize_sig(log_name, core_line)
            incidents.append({
                "sig": sig,
                "log_path": log_path,
                "log_name": log_name,
                "kind": "critical",
                "core_line": core_line[:220],
                "snippet": snippet,
            })
            continue
        m_b = _BURST_RE.search(ln)
        if m_b:
            bkey = f"{log_name}|{m_b.group(1)}"
            ts_list = [t for t in (bursts.get(bkey) or []) if now_ts - float(t) <= BURST_WINDOW_SEC]
            ts_list.append(now_ts)
            bursts[bkey] = ts_list
            if len(ts_list) >= BURST_THRESHOLD:
                bursts[bkey] = []
                sig = _normalize_sig(log_name, f"BURST:{m_b.group(1)}")
                snippet = "\n".join(x.rstrip() for x in lines[max(0, i - 3) : min(n, i + 2)])[-1200:]
                incidents.append({
                    "sig": sig,
                    "log_path": log_path,
                    "log_name": log_name,
                    "kind": "burst",
                    "core_line": f"5分钟内连续触发 {BURST_THRESHOLD} 次 {m_b.group(1)}",
                    "snippet": snippet,
                })
        i += 1

    dedup = {}
    for inc in incidents:
        dedup[inc["sig"]] = inc
    return list(dedup.values())


def notify_owner_qq(message: str) -> bool:
    owner_qq = _owner_qq()
    speak_py = xc.CODE / "speak.py"
    if not owner_qq or not speak_py.exists():
        _log(f"[告警跳过] 未配置 owner_qq 或缺少 speak.py: {message}")
        return False
    try:
        proc = subprocess.run(
            [sys.executable, str(speak_py), "qq", "private", owner_qq, message],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
        )
        ok = proc.returncode == 0
        _log(f"[QQ告警] ok={ok} msg={message[:80]}")
        return ok
    except Exception as exc:
        _log(f"[QQ告警异常] {exc}")
        return False


def _call_conv_service(method: str, body: dict, env: dict, timeout: float = 15.0) -> dict | None:
    addr = (env.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = (env.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    if not addr or not csrf:
        return None
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def _read_conv_last_response(cid: str) -> tuple[str, str]:
    """Read the latest assistant text response directly from the local conversation transcript."""
    brain_root = Path.home() / ".gemini" / "antigravity" / "brain" / cid / ".system_generated" / "logs"
    for fname in ("transcript_full.jsonl", "transcript.jsonl"):
        tpath = brain_root / fname
        if not tpath.is_file():
            continue
        try:
            lines = tpath.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for ln in reversed(lines):
            if '"PLANNER_RESPONSE"' not in ln:
                continue
            try:
                obj = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if obj.get("type") == "PLANNER_RESPONSE":
                content = str(obj.get("content") or obj.get("response") or "").strip()
                if content:
                    return content, str(obj.get("model") or "")
        break
    return "", ""


def dispatch_to_neon_healer(incident: dict, timeout: float = 240.0) -> tuple[str, str]:
    try:
        import antigravity_env
        env = antigravity_env.discover(verbose=False)
    except Exception as exc:
        return "ERROR", f"环境发现失败: {exc}"
    if not env or not env.get("ANTIGRAVITY_LS_ADDRESS"):
        return "ERROR", "未发现运行中的本地 Agent 服务"

    model = _healer_model()
    prompt = (
        f"【日志哨兵 · 自动故障修复工单】\n"
        f"本地日志哨兵在 `{incident['log_path']}` 捕获到异常：\n"
        f"- 故障指纹: `{incident['sig']}`\n"
        f"- 核心报错: `{incident['core_line']}`\n"
        f"- 日志上下文:\n```\n{incident['snippet']}\n```\n\n"
        f"请先定位源码确认根因；若可安全修复，先备份原文件再最小化修改并验证编译通过；禁止直接调用 speak.py。\n"
        f"结束时在最后一行严格输出：\n"
        f"- `[SENTINEL_VERDICT: FIXED] <一句话说明>`\n"
        f"- 或 `[SENTINEL_VERDICT: UNFIXABLE] <一句话原因与建议>`\n"
    )
    created = _call_conv_service(
        "CreateConversation",
        {"title": f"日志哨兵修复({incident['sig'][:6]})", "model": model, "tags": ["log-sentinel"], "prompt": [{"text": prompt}]},
        env,
        timeout=20.0,
    )
    if not isinstance(created, dict):
        return "ERROR", "创建修复会话失败"
    conv_obj = created.get("conversation") or created
    cid = str(conv_obj.get("id") or "").strip()
    if not cid:
        return "ERROR", "未返回 conversationId"

    try:
        deadline = time.time() + max(45.0, float(timeout))
        idle_since = 0.0
        last_reply = ""
        while time.time() < deadline:
            time.sleep(2.0)
            st = _call_conv_service("GetConversation", {"conversationId": cid}, env, timeout=10.0)
            conv_st = (st.get("conversation") or st) if isinstance(st, dict) else {}
            run_state = str(((conv_st.get("state") or {}).get("runState")) or "").upper()
            content, _m = _read_conv_last_response(cid)
            if content:
                last_reply = content.strip()
            if run_state == "RUN_STATE_IDLE":
                if last_reply:
                    m_fix = re.search(r"\[SENTINEL_VERDICT:\s*FIXED\]\s*(.*)", last_reply)
                    if m_fix:
                        return "FIXED", (m_fix.group(1).strip() or "已完成修复")[:240]
                    m_un = re.search(r"\[SENTINEL_VERDICT:\s*UNFIXABLE\]\s*(.*)", last_reply)
                    if m_un:
                        return "UNFIXABLE", (m_un.group(1).strip() or "需人工介入")[:240]
                    return "UNFIXABLE", f"未输出明确修复标记：{last_reply[-160:]}"
                if idle_since == 0.0:
                    idle_since = time.time()
                elif time.time() - idle_since >= 8.0:
                    return "ERROR", "修复会话空回复"
            else:
                idle_since = 0.0
        return "ERROR", f"修复超时（>{int(timeout)}s）"
    finally:
        _call_conv_service("UpdateConversation", {"conversationId": cid, "annotations": {"archived": True}}, env, timeout=8.0)


def scan_once(dry_run: bool = False) -> list[dict]:
    st = _load_state()
    offsets = st.setdefault("offsets", {})
    sigs = st.setdefault("signatures", {})
    now = time.time()
    st["heal_timestamps"] = [t for t in (st.get("heal_timestamps") or []) if now - float(t) < 3600.0]

    all_incidents: list[dict] = []
    for lp in _watch_logs():
        if not os.path.exists(lp):
            continue
        fsize = os.path.getsize(lp)
        if lp not in offsets:
            offsets[lp] = fsize
            continue
        prev_off = int(offsets.get(lp) or 0)
        if fsize < prev_off:
            prev_off = 0
        if fsize == prev_off:
            continue
        try:
            with open(lp, "rb") as f:
                f.seek(prev_off)
                chunk = f.read(min(fsize - prev_off, 256 * 1024))
                offsets[lp] = f.tell()
        except Exception:
            continue
        all_incidents.extend(extract_incidents_from_lines(lp, chunk.decode("utf-8", errors="replace").splitlines(), st, now=now))

    actions = []
    for inc in all_incidents:
        sig = inc["sig"]
        rec = sigs.get(sig) or {}
        if now - float(rec.get("last_ts") or 0.0) < SIG_COOLDOWN_SEC:
            continue
        prev_attempts = int(rec.get("attempts") or 0)
        rec["last_ts"] = now
        rec["core_line"] = inc["core_line"]
        if dry_run:
            actions.append({"sig": sig, "action": "dry_run", "core_line": inc["core_line"]})
            continue
        if prev_attempts >= 1:
            rec["attempts"] = prev_attempts + 1
            sigs[sig] = rec
            notify_owner_qq(f"日志哨兵抓到复发异常（上次修完再次出现，已停手防死循环）：{inc['log_name']} | {inc['core_line'][:140]}")
            actions.append({"sig": sig, "action": "recurrence_alert"})
            continue
        if len(st["heal_timestamps"]) >= MAX_HEALS_PER_HOUR:
            sigs[sig] = rec
            notify_owner_qq(f"一小时内自动修复已达上限({MAX_HEALS_PER_HOUR}次)触发熔断，新报错在 {inc['log_name']}：{inc['core_line'][:140]}")
            actions.append({"sig": sig, "action": "rate_limited_alert"})
            continue
        st["heal_timestamps"].append(now)
        rec["attempts"] = prev_attempts + 1
        sigs[sig] = rec
        _save_state(st)
        verdict, detail = dispatch_to_neon_healer(inc)
        st["history"].append({"time": datetime.now().strftime("%H:%M:%S"), "sig": sig, "verdict": verdict, "core": inc["core_line"][:100]})
        if verdict != "FIXED":
            notify_owner_qq(f"日志哨兵在 {inc['log_name']} 抓到异常，自动修复未通过（{verdict}）：{inc['core_line'][:100]} | {detail[:140]}")
        actions.append({"sig": sig, "verdict": verdict, "detail": detail})

    _save_state(st)
    return actions


def run_self_test() -> int:
    fake_state: dict = {"bursts": {}}
    sample_lines = [
        "[群聊静默旁观 · 0 Token] 群 100000001 | 群友: 悲报：测试失败",
        "[插话槽兜底补推] private_100000001 会话已空闲/超时，自动补推 1 条",
        "[libprotobuf ERROR] invalid UTF-8 data",
        "Traceback (most recent call last):",
        '  File "demo.py", line 42, in run',
        "    x = 1 / 0",
        "ZeroDivisionError: division by zero",
        "[OneBot API异常] get_image: timeout",
        "[OneBot API异常] get_image: timeout",
        "[OneBot API异常] get_image: timeout",
        "[OneBot API异常] get_image: timeout",
        "[OneBot API异常] get_image: timeout",
    ]
    incs = extract_incidents_from_lines("qq_nerve.log", sample_lines, fake_state, now=1000.0)
    assert len(incs) == 2, f"expected 2 incidents, got {len(incs)}"
    assert any(x["kind"] == "critical" and "ZeroDivisionError" in x["core_line"] for x in incs)
    assert any(x["kind"] == "burst" for x in incs)
    print("[self-test] ALL PASSED!")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="0-Token Log Sentinel & Auto-Healer")
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return run_self_test()
    if args.status:
        print(json.dumps(_load_state(), ensure_ascii=False, indent=2))
        return 0
    if args.once:
        print(json.dumps(scan_once(dry_run=args.dry_run), ensure_ascii=False, indent=2))
        return 0
    if args.watch:
        _log(f"[日志哨兵启动] 模型={_healer_model()} | 间隔={POLL_INTERVAL_SEC}s")
        scan_once(dry_run=False)
        while True:
            try:
                scan_once(dry_run=False)
            except Exception as exc:
                _log(f"[哨兵循环异常] {exc}")
            time.sleep(POLL_INTERVAL_SEC)
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
