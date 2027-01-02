"""星辉会话自动压缩脚本 (auto_compact.py)

功能：
1. 读取 active_brain.json 中所有可压缩会话（master、group_*、daily_routine），
   从 transcript_full.jsonl 精确读取最新一轮的真实上下文 Token（input_tokens + cache_read_tokens）。
2. 当某会话达到阈值（默认 100,000 tokens）且处于空闲状态（RUN_STATE_IDLE；master 额外要求静默满 3 分钟防打断）时：
   - 0-Token 本地提取最近若干轮真实对话摘要（主人/群友发了什么 + 星辉通过 speak.py 回了什么），彻底剥离历史图片与冗余日志；
   - 通过官方 agentapi new-conversation 创建清爽新会话，将前情提要注入初始上下文；
   - 原子更新 active_brain.json 路由（若为 master 则同步更新 conversation_id、master_conversation_id 及私聊别名路由）；
   - 通过官方 ConversationService/UpdateConversation 将旧会话归档（archived: true），保持侧边栏整洁。

CLI 用法：
  python auto_compact.py --check                   # 查看各会话当前 Token 占用
  python auto_compact.py --run                     # 对超阈值的空闲会话执行自动压缩
  python auto_compact.py --run --threshold 100000  # 指定阈值执行
  python auto_compact.py --force group_200000001  # 强制压缩指定路由
"""

from __future__ import annotations

import xh_config as xc

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime

BASE_DIR = str(xc.ROOT)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import brain_wakeup

DEFAULT_TOKEN_THRESHOLD = 100_000
MASTER_DEFAULT_TOKEN_THRESHOLD = 240_000  # 主控会话系统底座较重（工具+技能+记忆钩子约10万+），单独设高阈值防频繁误换窗
CHECK_INTERVAL_SEC = 300  # 守护进程巡检间隔：5 分钟
MIN_COMPACT_COOLDOWN_SEC = 600  # 同一路由至少间隔 10 分钟才再次压缩，防抖动
MASTER_IDLE_MIN_SEC = 240  # 主控会话额外要求静默满 4 分钟再自动换窗，避免 IDE 聊天中途打断
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_BRAIN_ROOT = os.path.expanduser(r"~\.gemini\antigravity\brain")
_STATE_FILE = os.path.join(BASE_DIR, "data", "auto_compact_state.json")
_last_poll_ts = 0.0


def _load_state() -> dict:
    try:
        if os.path.exists(_STATE_FILE):
            with open(_STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {"last_compacted": {}}


def _save_state(state: dict) -> None:
    tmp = f"{_STATE_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(os.path.dirname(_STATE_FILE), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _STATE_FILE)
    except Exception:
        pass
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _transcript_path(cid: str) -> str:
    full = os.path.join(_BRAIN_ROOT, cid, ".system_generated", "logs", "transcript_full.jsonl")
    if os.path.exists(full):
        return full
    return os.path.join(_BRAIN_ROOT, cid, ".system_generated", "logs", "transcript.jsonl")


def get_session_token_stats(cid: str) -> dict:
    """读取会话最新一轮的上下文 Token 数、文件大小与总行数。"""
    tpath = _transcript_path(cid)
    if not os.path.exists(tpath):
        return {"exists": False, "ctx_tokens": 0, "input_tokens": 0, "cache_tokens": 0, "size_kb": 0, "lines": 0, "model": ""}

    size_kb = os.path.getsize(tpath) // 1024
    ctx_tokens = 0
    in_tok = 0
    cache_tok = 0
    model = ""
    line_count = 0
    try:
        with open(tpath, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        line_count = len(lines)
        for ln in reversed(lines):
            if '"PLANNER_RESPONSE"' not in ln:
                continue
            try:
                obj = json.loads(ln)
            except Exception:
                continue
            if obj.get("type") == "PLANNER_RESPONSE":
                in_tok = int(obj.get("input_tokens") or 0)
                cache_tok = int(obj.get("cache_read_tokens") or 0)
                ctx_tokens = in_tok + cache_tok
                model = str(obj.get("model") or "")
                if ctx_tokens > 0:
                    break
    except Exception:
        pass

    return {
        "exists": True,
        "ctx_tokens": ctx_tokens,
        "input_tokens": in_tok,
        "cache_tokens": cache_tok,
        "size_kb": size_kb,
        "lines": line_count,
        "model": model,
    }


def _call_conversation_service(method: str, body: dict, env: dict, timeout: int = 10) -> dict | None:
    addr = (env.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = (env.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    if not addr or not csrf:
        return None
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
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


def is_conversation_idle(cid: str, env: dict) -> bool:
    """检查会话是否处于 RUN_STATE_IDLE；接口不可用时通过文件最近修改时间兜底判断。"""
    res = _call_conversation_service("GetConversation", {"conversationId": cid}, env)
    if isinstance(res, dict):
        conv = res.get("conversation") or res
        run_state = ((conv.get("state") or {}).get("runState") or "").upper()
        if run_state:
            return run_state == "RUN_STATE_IDLE"
    # 兜底：transcript 超过 45 秒未写入视为当前空闲
    tpath = _transcript_path(cid)
    if os.path.exists(tpath):
        return (time.time() - os.path.getmtime(tpath)) >= 45.0
    return True


def archive_conversation(cid: str, env: dict) -> bool:
    res = _call_conversation_service(
        "UpdateConversation",
        {"conversationId": cid, "annotations": {"archived": True}},
        env,
    )
    return isinstance(res, dict) and bool(res.get("conversation") or res.get("id"))


def _extract_transcript_records(cid: str, max_lines: int = 300) -> list[dict]:
    """从旧会话 transcript.jsonl 提取真实原话记录（剥离图片、系统注入块与未发送成功的草稿）。"""
    tpath = _transcript_path(cid)
    if not os.path.exists(tpath):
        return []

    records: list[dict] = []
    try:
        with open(tpath, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()

        slice_lines = lines[-max_lines:]
        parsed_objs = []
        for ln in slice_lines:
            try:
                parsed_objs.append(json.loads(ln))
            except Exception:
                parsed_objs.append({})

        base_ts = os.path.getmtime(tpath)
        total_n = max(1, len(parsed_objs))

        for idx, obj in enumerate(parsed_objs):
            typ = obj.get("type", "")
            est_ts = base_ts - (total_n - idx) * 2.0

            if typ == "USER_INPUT":
                raw_u = str(obj.get("content") or "")
                um = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw_u, re.S)
                utxt = um.group(1).strip() if um else raw_u.strip()
                if not utxt or utxt.startswith("【星辉主控") or utxt.startswith("【星辉端侧专属分身"):
                    continue
                utxt = re.sub(r"\s+", " ", utxt)
                records.append({"sender_name": "主人(IDE)", "role": "user", "content": utxt, "ts": est_ts})

            elif typ == "SYSTEM_MESSAGE":
                content = str(obj.get("content") or "")
                if "正文:" not in content:
                    continue
                sender_m = re.search(r"昵称:\s*([^)\n]+)", content)
                sender = sender_m.group(1).strip() if sender_m else "群友"
                mid_m = re.search(r"消息ID:\s*(\d+)", content)
                mid = mid_m.group(1).strip() if mid_m else ""
                body_start = content.find("正文:") + 3
                body_tail = content[body_start:].replace("\r\n", "\n")
                m_stop = re.search(
                    r"(?:^|\n)\s*(?:附带图片|【本群|【生命节律】|【星辉当前生命节律|【主人私聊】|【主人身份|【记忆参考|【记忆操作回执】|【看图避坑】|【防冒充|【冷档案馆|【反复读|回复规则)",
                    body_tail,
                )
                if m_stop:
                    body_tail = body_tail[:m_stop.start()]
                body_clean = re.sub(r"\s+", " ", body_tail).strip()
                if not body_clean or body_clean == "(空消息/纯媒体)":
                    continue
                records.append({"sender_name": sender, "role": "user", "content": body_clean, "msg_id": mid, "ts": est_ts})

            elif typ == "PLANNER_RESPONSE":
                tool_outputs: list[str] = []
                for nxt in parsed_objs[idx + 1 : idx + 6]:
                    nt = nxt.get("type", "")
                    if nt == "GENERIC":
                        tool_outputs.append(str(nxt.get("content") or ""))
                    elif nt == "PLANNER_RESPONSE":
                        break
                joined_out = "\n".join(tool_outputs)
                sent_ok = ("[星辉亲口发送 · QQ]" in joined_out and "成功" in joined_out)

                for tc in (obj.get("tool_calls") or []):
                    if tc.get("name") != "run_command":
                        continue
                    args = tc.get("arguments") or tc.get("args") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = {}
                    cmd = str(args.get("CommandLine") or "")
                    if "speak.py" not in cmd or not sent_ok:
                        continue
                    m = re.search(r'speak\.py["\']?\s+qq\s+(?:group|private)\s+\d+\s+"([^"]+)"', cmd)
                    if not m:
                        m = re.search(r"speak\.py[\"']?\s+qq\s+(?:group|private)\s+\d+\s+'([^']+)'", cmd)
                    if m:
                        reply_txt = re.sub(r"\s+", " ", m.group(1)).strip()
                        if reply_txt:
                            records.append({"sender_name": "星辉", "role": "assistant", "content": reply_txt, "ts": est_ts})
    except Exception:
        return []

    deduped: list[dict] = []
    for rec in records:
        if not deduped or (deduped[-1]["sender_name"], deduped[-1]["content"]) != (rec["sender_name"], rec["content"]):
            deduped.append(rec)
    return deduped


def _score_quote_humanity(rec: dict) -> float:
    """为旧窗原话打分，挑出最有情绪温度、约定感或金句感的原话（防会议纪要化）。"""
    txt = rec.get("content") or ""
    if len(txt) < 8 or len(txt) > 180:
        return 0.0
    score = 0.0
    if any(k in txt for k in ("约定", "记住", "以后", "希望", "其实", "说实话", "觉得", "焦虑", "开心", "难过", "喜欢", "讨厌", "委屈", "感动")):
        score += 2.5
    if any(k in txt for k in ("！", "!", "？", "?")):
        score += 1.0
    if 15 <= len(txt) <= 90:
        score += 1.0
    if rec.get("role") == "user":
        score += 0.6
    return score


def _clean_quote_prefix(text: str) -> str:
    """折叠多层嵌套的【引用 xxx (QQ:...) 的原消息 (ID:...)】: 前缀，避免吃光截断额度导致正文丢失。"""
    if not text:
        return ""
    pattern = re.compile(r"【引用\s*([^(\】]+?)\s*(?:\(QQ:\d+\)\s*)?的原消息\s*\(ID:[^)]+\)】\s*[:：]?\s*")
    names = []
    cur = text
    while True:
        m = pattern.match(cur)
        if not m:
            break
        who = m.group(1).strip()
        if who and (not names or names[-1] != who):
            names.append(who)
        cur = cur[m.end():].lstrip()
    cur = re.sub(r"\s+", " ", cur).strip()
    if names:
        tag = f"[引用{names[0]}]"
        return f"{tag} {cur}" if cur else tag
    return cur


def _load_recent_group_corpus(group_id: str, limit: int = 20) -> list[dict]:
    """读取 group_corpus/<gid>.jsonl 末尾真实群聊流水（补齐未被艾特的群友上下文）。"""
    path = os.path.join(BASE_DIR, "data", "group_corpus", f"{group_id}.jsonl")
    if not os.path.exists(path):
        return []
    recs: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            tail = f.readlines()[-max(limit * 2, 40):]
        for line in tail:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            txt = _clean_quote_prefix(str(obj.get("text") or "").strip())
            if not txt:
                continue
            name = str(obj.get("name") or obj.get("uid") or "群友").strip()
            ts = float(obj.get("ts") or 0.0)
            recs.append({
                "sender_name": name,
                "role": "user",
                "content": txt,
                "ts": ts,
            })
    except Exception:
        return []
    return recs[-limit:]


def extract_recent_digest(
    cid: str,
    max_events: int = 20,
    max_chars: int = 3800,
    route_key: str = "",
    owner_qq: int = 0,
) -> str:
    """
    0-Token 冷热分离换窗引擎：
    1. 将旧会话原话全量冷归档到 chat_archive.db（严格按路由物理隔离）；
    2. 生成「防会议纪要化」热交接快照：近期原话现场 + 原话金句摘录 + 情绪余温与未完话题钩子。
    """
    records = _extract_transcript_records(cid, max_lines=300)
    if not records:
        return ""

    # 1. 冷存不压缩：换窗前把旧会话原话顺手全量入库 + 写入 L1 高线索目录指针
    if route_key:
        archive_route = f"private_{owner_qq}" if route_key == "master" else route_key
        try:
            import chat_archive
            chat_archive.archive_transcript_batch(archive_route, records)
            # 查出该路由本次归档对应的起止 msg_id，写入 L1 compact 目录指针
            _s_id, _e_id = chat_archive.get_recent_msg_span(archive_route, len(records))
            _brief_lines = [
                f"{r['sender_name']}: {r['content'].replace('|||', ' / ')[:60]}"
                for r in records[-6:]
            ]
            chat_archive.add_l1_index(
                route_key=archive_route,
                kind="compact",
                title=f"换窗切片 {cid[:8]} ({len(records)}条原话)",
                summary=" | ".join(_brief_lines),
                start_msg_id=_s_id,
                end_msg_id=_e_id,
                msg_count=len(records),
                tags=f"compact,{cid[:8]},{archive_route}",
            )
            chat_archive.sync_daily_l1_index()
        except Exception:
            pass

    # 2. 近期原话现场（群聊自动合并 group_corpus 真实流水 + 星辉回复，清洗多层引用前缀，防止正文被截断）
    merged_records = list(records)
    if route_key.startswith("group_"):
        gid = route_key.split("_", 1)[1].strip()
        corpus_recs = _load_recent_group_corpus(gid, limit=max_events)
        if corpus_recs:
            min_corpus_ts = min(r["ts"] for r in corpus_recs if r.get("ts")) if any(r.get("ts") for r in corpus_recs) else 0.0
            bot_replies = [
                r for r in records
                if r.get("role") == "assistant" and (not min_corpus_ts or float(r.get("ts") or 0.0) >= min_corpus_ts - 120.0)
            ]
            combined = corpus_recs + bot_replies
            combined.sort(key=lambda x: float(x.get("ts") or 0.0))
            dedup_merged: list[dict] = []
            for r in combined:
                c_clean = _clean_quote_prefix(r["content"].replace("|||", " / "))
                if not c_clean:
                    continue
                if dedup_merged and dedup_merged[-1]["sender_name"] == r["sender_name"] and dedup_merged[-1]["content"] == c_clean:
                    continue
                dedup_merged.append({**r, "content": c_clean})
            if dedup_merged:
                merged_records = dedup_merged

    recent_recs = merged_records[-max_events:]
    recent_lines = []
    for r in recent_recs:
        c = _clean_quote_prefix(r["content"].replace("|||", " / "))
        if len(c) > 180:
            c = c[:180] + "…"
        recent_lines.append(f"- {r['sender_name']}: {c}")

    # 3. 从更早的旧窗原话里捞 2~3 条高情绪/有约定的原话金句（一字不改，不官腔改写）
    earlier_recs = records[:-min(max_events, len(records))]
    quotes: list[str] = []
    if earlier_recs:
        ranked = sorted(earlier_recs, key=_score_quote_humanity, reverse=True)
        for q in ranked:
            if _score_quote_humanity(q) < 2.0:
                break
            qc = _clean_quote_prefix(q["content"].replace("|||", " / "))
            if len(qc) > 120:
                qc = qc[:120] + "…"
            line = f"- {q['sender_name']} 原话: 「{qc}」"
            if line not in quotes:
                quotes.append(line)
            if len(quotes) >= 3:
                break

    # 4. 情绪余温、未完话题钩子与近期工程上下文（master 专属连续性增强）
    hooks: list[str] = []
    try:
        import life_rhythm as _lr_snap
        snap = _lr_snap.get_emotion_snapshot()
        m_lbl = snap.get("mood_label") or ""
        if m_lbl:
            hooks.append(f"当前心境余温：{m_lbl}（心情 {snap.get('mood', 75)}/100，兴致 {snap.get('arousal', 55)}）")
    except Exception:
        pass
    for r in reversed(recent_recs[-5:]):
        hc = _clean_quote_prefix(r["content"].replace("|||", " / "))
        if any(tok in hc for tok in ("？", "?", "要不要", "下一步", "等会儿", "一会儿", "记得", "打算", "升级", "继续")):
            if len(hc) > 100:
                hc = hc[:100] + "…"
            hooks.append(f"未完话题钩子（{r['sender_name']}）：{hc}")
            break

    if route_key == "master":
        # 近期热态工作快照（<1KB）：当前分支/最新提交 + 近 60 分钟改动文件（含子目录）
        try:
            hot_items = []
            if os.path.isdir(os.path.join(BASE_DIR, ".git")):
                _gp = subprocess.run(
                    ["git", "log", "-n", "1", "--oneline", "--decorate"],
                    cwd=BASE_DIR, capture_output=True, text=True, timeout=3, encoding="utf-8", errors="replace",
                )
                if _gp.returncode == 0 and _gp.stdout.strip():
                    hot_items.append("最新提交：" + _gp.stdout.strip()[:90])
            now_t = time.time()
            recent_files = []
            _skip_dirs = {".git", ".venv", "venv", "__pycache__", "data", "logs", "node_modules"}
            for _root, _dirs, _files in os.walk(BASE_DIR):
                _dirs[:] = [d for d in _dirs if d not in _skip_dirs]
                for fn in _files:
                    if not fn.endswith((".py", ".html", ".yml", ".yaml", ".md")):
                        continue
                    fp = os.path.join(_root, fn)
                    try:
                        mt = os.path.getmtime(fp)
                    except OSError:
                        continue
                    if now_t - mt <= 3600:
                        rel = os.path.relpath(fp, BASE_DIR).replace("\\", "/")
                        recent_files.append((mt, rel))
            recent_files.sort(reverse=True)
            if recent_files:
                hot_items.append("近1小时改动：" + ", ".join(rel for _, rel in recent_files[:6]))
            if hot_items:
                hooks.append("热态快照：" + " | ".join(hot_items))
        except Exception:
            pass
        # 未来 12 小时内即将触发的提醒
        try:
            import reminder as _rem_mod
            now_t = time.time()
            soon = [
                f"{i.get('at_text', '')[-5:]} {i.get('text', '')[:28]}"
                for i in _rem_mod.list_all()
                if not i.get("done") and now_t < float(i.get("ts") or 0) <= now_t + 12 * 3600
            ][:3]
            if soon:
                hooks.append("近期提醒：" + "；".join(soon))
        except Exception:
            pass

    sections = []
    if quotes:
        sections.append("【旧窗原话金句（保留原味，不官腔改写）】\n" + "\n".join(quotes))
    sections.append("【近期原话现场】\n" + "\n".join(recent_lines))
    if hooks:
        sections.append("【情绪余温与未完钩子】\n" + "\n".join(f"- {h}" for h in hooks))

    digest = "\n".join(sections)
    if len(digest) > max_chars:
        digest = digest[-max_chars:]
        nl = digest.find("\n")
        if nl != -1:
            digest = digest[nl + 1 :]
    return digest


def _is_compactable_route(route_key: str) -> bool:
    if route_key == "master" or route_key.startswith("group_") or route_key == "daily_routine":
        return True
    if route_key.startswith("private_"):
        cfg = brain_wakeup.load_brain_config()
        owner_qq = str(cfg.get("owner_qq", ""))
        return route_key != f"private_{owner_qq}"
    return False


def _effective_threshold_for_route(route_key: str, cfg: dict, override: int | None = None) -> int:
    if override and int(override) > 0:
        return int(override)
    if route_key == "master":
        return int(cfg.get("master_auto_compact_token_threshold") or MASTER_DEFAULT_TOKEN_THRESHOLD)
    return int(cfg.get("auto_compact_token_threshold") or DEFAULT_TOKEN_THRESHOLD)


def check_background_work_safety(route_key: str) -> tuple[bool, str]:
    """换窗前安全守卫：检测活跃任务锁、在途画图/媒体进程、训练进程、显存让渡锁与监听任务，杜绝误杀长任务或截断丢图。"""
    # 1. 检查全局任务锁 active_task.json
    try:
        import task_guard
        if task_guard.is_task_busy():
            return False, "检测到 active_task.json 任务锁正在执行中，推迟换窗"
    except Exception:
        pass

    # 1.5 检查在途画图/动图/唱歌/视频解析进程（全路由生效：画图期间即便回执解了任务锁且会话短暂 IDLE 也绝不换窗）
    try:
        import proc_utils
        media_jobs = proc_utils.detect_active_media_tasks()
        if media_jobs:
            names = ", ".join(f"{m['task']}(PID {m['pid']})" for m in media_jobs[:3])
            return False, f"检测到在途画图/媒体任务进程 ({names})，推迟换窗以防成图回调丢失"
    except Exception:
        pass

    if route_key == "master":
        # 2. 检查显存让渡锁 .pause_sovits（通常代表正在跑本地训练/微调）
        pause_flag = os.path.join(BASE_DIR, "data", ".pause_sovits")
        if os.path.exists(pause_flag) and (time.time() - os.path.getmtime(pause_flag) < 7200):
            return False, "检测到显存训练让渡锁 (.pause_sovits)，推迟主控换窗以防带断后台训练"

        # 3. 检查活跃训练/微调/数据预处理进程
        try:
            import proc_utils
            heavy = proc_utils.detect_heavy_training_processes()
            if heavy:
                names = ", ".join(f"PID {h['pid']}" for h in heavy[:3])
                return False, f"检测到活跃重型后台/训练进程 ({names})，推迟主控换窗"
        except Exception:
            pass

        # 4. 检查 watched_jobs.json 是否有监控中的长耗时任务
        wj_path = os.path.join(BASE_DIR, "data", "watched_jobs.json")
        if os.path.exists(wj_path):
            try:
                with open(wj_path, "r", encoding="utf-8") as f:
                    jobs = json.load(f)
                if isinstance(jobs, list) and jobs:
                    return False, f"检测到 {len(jobs)} 个受监控的后台长任务正在运行，推迟主控换窗"
            except Exception:
                pass

    return True, "safe"


def compact_route(route_key: str, force: bool = False, threshold: int | None = None) -> tuple[bool, str]:
    """对指定路由执行压缩（新建轻量会话 + 迁移前情提要 + 归档旧会话）。"""
    if not _is_compactable_route(route_key):
        return False, f"路由 {route_key} 不参与独立自动压缩（请通过其主路由压缩）"

    cfg = brain_wakeup.load_brain_config()
    eff_threshold = _effective_threshold_for_route(route_key, cfg, override=threshold)
    sessions = cfg.get("sessions") or {}
    old_cid = str(sessions.get(route_key) or "").strip()
    if not old_cid:
        return False, f"路由 {route_key} 当前没有活跃会话"

    stats = get_session_token_stats(old_cid)
    ctx_tokens = stats["ctx_tokens"]
    if not force and ctx_tokens < eff_threshold:
        return False, f"{route_key} 当前 {ctx_tokens:,} tokens < 阈值 {eff_threshold:,}，无需压缩"

    if not force:
        safe_ok, safe_reason = check_background_work_safety(route_key)
        if not safe_ok:
            return False, f"{route_key} ({old_cid[:8]}) {safe_reason}"

    env = brain_wakeup._build_agentapi_env()
    if not env.get("ANTIGRAVITY_LS_ADDRESS"):
        env = brain_wakeup._build_agentapi_env(force_rediscover=True)
    if not env.get("ANTIGRAVITY_LS_ADDRESS"):
        return False, "未发现运行中的 Antigravity Language Server"

    if not force and not is_conversation_idle(old_cid, env):
        return False, f"{route_key} ({old_cid[:8]}) 当前正在运行中，跳过本次压缩"

    if not force and route_key == "master":
        idle_min_sec = int(cfg.get("master_idle_min_sec") or MASTER_IDLE_MIN_SEC)
        tpath = _transcript_path(old_cid)
        if os.path.exists(tpath):
            idle_elapsed = time.time() - os.path.getmtime(tpath)
            if idle_elapsed < idle_min_sec:
                return False, (
                    f"master ({old_cid[:8]}) 刚活跃过 ({int(idle_elapsed)}s < {idle_min_sec}s 保护期)，"
                    f"跳过本次自动压缩"
                )

    owner_qq_val = int(cfg.get("owner_qq", 0))
    owner_douyin_val = cfg.get("owner_douyin_id", "")
    owner_bili_val = cfg.get("owner_bilibili_id", "")
    digest = extract_recent_digest(old_cid, route_key=route_key, owner_qq=owner_qq_val)
    ls_exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE") or brain_wakeup.DEFAULT_LS_EXE

    digest_block = (
        f"\n【上一段会话压缩前情提要（历史图片已自动清理，仅保留近期话题脉络）】\n{digest}\n"
        if digest
        else "\n【上一段会话已自动压缩归档，无须重复回顾旧图】\n"
    )

    if route_key == "master":
        title = cfg.get("bot_name", "助手") + "·主控"
        default_model = str(cfg.get("master_model") or "")
        v2_block = ""
        try:
            import memory_v2 as _mv2
            v2_block = _mv2.load_summary_for_prompt()
        except Exception:
            v2_block = ""
        init_prompt = xc.agent_context(route_key) + v2_block + digest_block + "等待新消息。"
    else:
        is_non_owner_priv = route_key.startswith("private_") and route_key != f"private_{owner_qq_val}"
        title_hint = (
            f"QQ群聊_{route_key.split('_', 1)[1]}"
            if route_key.startswith("group_")
            else (
                f"QQ好友私聊_{route_key.split('_', 1)[1]}"
                if is_non_owner_priv
                else ("日常营业与定时任务" if route_key == "daily_routine" else route_key)
            )
        )
        title = f"星辉·{title_hint}"
        group_models = cfg.get("group_models") if isinstance(cfg.get("group_models"), dict) else {}
        if route_key in group_models and str(group_models.get(route_key) or "").strip():
            default_model = str(group_models.get(route_key)).strip()
        elif route_key == "daily_routine":
            default_model = str(cfg.get("daily_routine_model") or "").strip()
        else:
            default_model = str(cfg.get("default_group_model") or "").strip()
        init_prompt = xc.agent_context(route_key) + digest_block + "等待新消息。"

    cmd = [ls_exe, "agentapi", "new-conversation", f"--title={title}"]
    if default_model:
        cmd.append(f"--model={default_model}")
    cmd.append(init_prompt)

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
            creationflags=CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            env=env,
        )
    except Exception as exc:
        return False, f"创建压缩新会话超时/异常: {exc}"

    rout = ((proc.stdout or "") + (proc.stderr or "")).strip()
    new_cid = ""
    try:
        rjson = json.loads(rout)
        new_cid = rjson.get("response", {}).get("newConversation", {}).get("conversationId", "")
    except Exception:
        pass
    if not new_cid:
        m = re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", rout)
        if m:
            new_cid = m.group(0)

    if proc.returncode != 0 or not new_cid:
        return False, f"创建压缩新会话失败: code={proc.returncode}, out={rout[:120]}"

    # 原子更新 active_brain.json 路由（临时文件 + os.replace 防跨进程读写撞车）
    with brain_wakeup._counter_lock:
        latest_cfg = brain_wakeup.load_brain_config()
        if "sessions" not in latest_cfg or not isinstance(latest_cfg["sessions"], dict):
            latest_cfg["sessions"] = {}
        latest_cfg["sessions"][route_key] = new_cid
        if route_key == "master":
            latest_cfg["conversation_id"] = new_cid
            latest_cfg["master_conversation_id"] = new_cid
            owner_qq_key = f"private_{latest_cfg.get('owner_qq', owner_qq_val)}"
            latest_cfg["sessions"][owner_qq_key] = new_cid
        tmp_path = f"{brain_wakeup.ACTIVE_BRAIN_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as wf:
            json.dump(latest_cfg, wf, ensure_ascii=False, indent=2)
        os.replace(tmp_path, brain_wakeup.ACTIVE_BRAIN_FILE)

    archived = archive_conversation(old_cid, env)
    st = _load_state()
    st.setdefault("last_compacted", {})[route_key] = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "ts": time.time(),
        "old_cid": old_cid,
        "new_cid": new_cid,
        "old_tokens": ctx_tokens,
        "archived": archived,
    }
    _save_state(st)

    return True, (
        f"{route_key} 自动压缩完成: {old_cid[:8]} ({ctx_tokens:,} tokens) -> "
        f"{new_cid[:8]} (archived={archived})"
    )


def check_and_compact_sessions(force_poll: bool = False, threshold: int | None = None) -> list[str]:
    """供守护进程定时调用的入口：默认每 5 分钟巡检一次，超阈值即自动压缩。"""
    global _last_poll_ts
    now = time.time()
    if not force_poll and (now - _last_poll_ts < CHECK_INTERVAL_SEC):
        return []
    _last_poll_ts = now

    cfg = brain_wakeup.load_brain_config()
    sessions = cfg.get("sessions") or {}
    st = _load_state()
    last_map = st.get("last_compacted") or {}

    results: list[str] = []
    for route_key, cid in list(sessions.items()):
        if not _is_compactable_route(route_key) or not cid:
            continue
        last_ts = float((last_map.get(route_key) or {}).get("ts") or 0.0)
        if not force_poll and (now - last_ts < MIN_COMPACT_COOLDOWN_SEC):
            continue
        eff_threshold = _effective_threshold_for_route(route_key, cfg, override=threshold)
        stats = get_session_token_stats(str(cid))
        if stats["ctx_tokens"] >= eff_threshold:
            ok, msg = compact_route(route_key, force=False, threshold=eff_threshold)
            if ok:
                results.append(msg)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="星辉会话自动压缩工具")
    parser.add_argument("--check", action="store_true", help="查看所有活跃会话的当前上下文 Token 占用")
    parser.add_argument("--run", action="store_true", help="检查并压缩所有超过阈值的空闲群/定时会话")
    parser.add_argument("--force", metavar="ROUTE_KEY", help="强制压缩指定路由（如 group_200000001）")
    parser.add_argument("--threshold", type=int, default=0, help="自定义触发阈值（默认读取配置或 100000）")
    args = parser.parse_args()

    cfg = brain_wakeup.load_brain_config()
    threshold = args.threshold or int(cfg.get("auto_compact_token_threshold") or DEFAULT_TOKEN_THRESHOLD)

    if args.force:
        ok, msg = compact_route(args.force, force=True, threshold=threshold)
        print(("[OK] " if ok else "[SKIP/ERR] ") + msg)
        return 0 if ok else 1

    if args.run:
        res = check_and_compact_sessions(force_poll=True, threshold=threshold)
        if not res:
            print(f"[auto_compact] 巡检完成（阈值 {threshold:,} tokens），暂无需要压缩的空闲会话。")
        else:
            for r in res:
                print(f"[auto_compact] {r}")
        return 0

    # 默认 --check
    sessions = cfg.get("sessions") or {}
    master_th = _effective_threshold_for_route("master", cfg, override=args.threshold or None)
    group_th = _effective_threshold_for_route("group_x", cfg, override=args.threshold or None)
    print(f"=== 星辉会话 Token 监控 (主控阈值: {master_th:,} | 群/日常阈值: {group_th:,}) ===")
    seen_master = False
    for route_key, cid in sessions.items():
        if route_key == "private_" + str(cfg.get("owner_qq")) and seen_master:
            continue
        if route_key == "master":
            seen_master = True
        stats = get_session_token_stats(str(cid))
        r_th = _effective_threshold_for_route(route_key, cfg, override=args.threshold or None)
        flag = ""
        if route_key == "master":
            safe_ok, safe_msg = check_background_work_safety("master")
            guard_tag = "" if safe_ok else " · 任务守卫保护中"
            flag = f" [主控·待压缩{guard_tag}]" if stats["ctx_tokens"] >= r_th else f" [主控·正常{guard_tag}]"
        elif _is_compactable_route(route_key):
            flag = " [待压缩]" if stats["ctx_tokens"] >= r_th else " [正常]"
        else:
            flag = " [跟随主路由]"
        print(
            f"  {route_key:20s} | {str(cid)[:8]} | ctx={stats['ctx_tokens']:7,d}/{r_th//1000}k tok "
            f"| {stats['size_kb']:4d}KB | {stats['model']}{flag}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
