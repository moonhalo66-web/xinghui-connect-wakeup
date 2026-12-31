# -*- coding: utf-8 -*-
r"""
星辉本体发声器官 (speak.py)
供星辉本体 (Antigravity Gemini 会话) 亲口向 QQ 或抖音发送真实回复。
用法:
  1. QQ 私聊:
     python "speak.py" qq private 100000001 "回复文字"
  2. QQ 群聊 (可选 --at <qq> 或 --reply <msg_id>):
     python "speak.py" qq group <群号> "回复文字" --at 100000001
  3. 抖音私信:
     python "speak.py" douyin "Owner" "回复文字"
"""
from __future__ import annotations

import xh_config as xc

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request

if sys.platform == "win32":
    try:
        if sys.stdin:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        if sys.stdout:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if sys.stderr:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from brain_wakeup import load_brain_config
from safety_guard import sanitize_public_text
import checkpoint_guard
from task_guard import clear_active_task, is_message_recalled

# 强制本机回环直连，绝不经过系统代理 (7897)
for k in ["HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy"]:
    os.environ.pop(k, None)

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post_json(url: str, payload: dict, timeout: int = 20) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8", errors="replace")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8",
                 **(xc.onebot_headers() if url.startswith(xc.onebot_url() + "/") else {})},
    )
    try:
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        err_raw = exc.read().decode("utf-8", errors="replace")
        try:
            return json.loads(err_raw)
        except Exception:
            return {"ok": False, "error": f"HTTP {exc.code}: {err_raw[:200]}"}


def _redact_hardware_specs(text: str, scene_label: str) -> str:
    """兼容旧调用入口：统一委派给 safety_guard 进行硬件与底层机密脱敏。"""
    from safety_guard import redact_hardware_specs, redact_internal_leaks, redact_pii
    out, hit_hw = redact_hardware_specs(text)
    out, hit_sys = redact_internal_leaks(out)
    out, hit_pii = redact_pii(out)
    if hit_hw or hit_sys or hit_pii:
        print(f"[{scene_label}安全脱敏] 已自动脱敏硬件/系统内幕/隐私内容！")
    return out


_EMOTION_STYLE_HINTS = (
    (("委屈", "难过", "伤心", "低落", "想哭", "失落", "心酸", "被冷落"), "sad"),
    (("撒娇", "害羞", "脸红", "黏", "小声", "不好意思"), "shy"),
    (("傲娇", "嘴硬", "不服", "哼", "别扭"), "tsundere"),
    (("惊", "哇", "吓", "意外", "兴奋", "激动"), "surprised"),
    (("开心", "高兴", "得意", "美滋滋", "乐", "雀跃"), "playful"),
    (("温柔", "安抚", "暖", "轻声", "踏实"), "gentle"),
    (("困", "懒", "累", "摸鱼", "犯困", "没劲"), "lazy"),
    (("气", "烦", "恼", "不爽", "火大"), "angry"),
)


def _infer_style_from_emotion(emotion: str | None) -> str | None:
    """没显式给 --style 时，从 --emotion 的措辞里猜一个语音情绪。"""
    if not emotion:
        return None
    for words, style in _EMOTION_STYLE_HINTS:
        if any(w in emotion for w in words):
            return style
    return None


_TEXT_STYLE_HINTS = (
    (("哈哈哈", "笑死", "好耶", "太好玩", "绝了", "好耶"), "playful"),
    (("难过", "想哭", "算了", "没人", "走吧", "睡不着"), "sad"),
    (("烦死", "气死", "讨厌", "别闹", "滚", "闭嘴"), "angry"),
    (("哇", "居然", "真的假的", "啊？", "不是吧"), "surprised"),
    (("懒", "困", "不想动", "让我躺", "累死"), "lazy"),
    (("乖", "别怕", "我陪你", "没事的", "慢慢来"), "gentle"),
    (("哼", "才不", "凭什么", "谁要", "少来"), "tsundere"),
)


def _infer_style_from_text(text: str | None) -> str | None:
    """群里即兴发语音时，按那句话本身的语气猜风格。"""
    if not text:
        return None
    t = text.strip()
    for words, style in _TEXT_STYLE_HINTS:
        if any(w in t for w in words):
            return style
    if t.endswith(("？", "?")):
        return "gentle"
    if t.endswith(("！", "!")):
        return "playful"
    if t.endswith(("…", "...")) or "……" in t:
        return "shy"
    return None


def _generate_tts_audio(text: str, voice: str = "zh-CN-XiaoyiNeural", style: str | None = None, speed: float = 1.0, speaker: str | None = None, out_mp3: str | None = None) -> str | None:
    """调用统一语音合成引擎 voice_engine (IndexTTS-2.5 / CosyVoice3 / GPT-SoVITS + 口语化清洗 + 响度均衡)。"""
    try:
        import voice_engine
        return voice_engine.synthesize_speech(text, style=style, speed=speed, voice=voice, speaker=speaker, out_mp3=out_mp3)
    except Exception as e:
        print(f"[TTS引擎调用异常] {e}")
        return None


def _safe_file_uri(path: str) -> str:
    """将本地绝对路径转为安全的 file:/// URI，防止路径含 %/#/?/空格 导致 NapCat 识别 URL 失败。"""
    from urllib.parse import quote
    abs_p = os.path.abspath(path).replace("\\", "/")
    return "file:///" + quote(abs_p, safe="/:")


def _safe_upload_file(abs_fp: str, display_name: str) -> tuple[str, str]:
    """当上传路径或展示名含 %/#/? 等 URI 保留字符时，自动暂存无特殊字符的安全副本再上传。"""
    import shutil
    bad_chars = ("%", "#", "?")
    safe_name = display_name
    for ch in bad_chars:
        safe_name = safe_name.replace(ch, "")
    if not safe_name.strip():
        safe_name = "file.bin"
    if any(ch in abs_fp for ch in bad_chars):
        stage_dir = os.path.join(str(xc.ROOT / "scratch"), "_upload_stage")
        os.makedirs(stage_dir, exist_ok=True)
        staged = os.path.join(stage_dir, safe_name)
        shutil.copy2(abs_fp, staged)
        return staged, safe_name
    return abs_fp, safe_name


def _images_ok(text, image_path):
    paths = re.findall(r"\[图片:([^\]]*)\]", text or "")
    if image_path is not None:
        paths.append(image_path)
    for path in dict.fromkeys(paths):
        try:
            ok, reason = checkpoint_guard.verify_image_artifact(str(path).strip())
        except Exception as exc:
            ok, reason = False, type(exc).__name__
        if not ok:
            print(f"图片已拦截：{reason}")
            return False
    return True


def _send_single_qq_msg(onebot_api: str, chat_type: str, target_id: int, text: str, at_qq: int | str | None = None, reply_id: int | None = None, image_path: str | None = None, voice_path: str | None = None, video_path: str | None = None, *, can_send=None) -> bool | None:
    """None 表示因撤回而取消，False 表示传输失败。"""
    segments = []
    # 主人铁律：全场景物理禁用 QQ 引用气泡，避免群聊/私聊死板引用别人的消息（保留上层撤回拦截校验）
    if text:
        text = re.sub(r"\[CQ:reply,[^\]]+\]\s*", "", text)
    if chat_type == "group" and at_qq:
        segments.append({"type": "at", "data": {"qq": str(at_qq)}})
        if text and not text.startswith(" "):
            text = " " + text

    # 语音段
    if voice_path and os.path.exists(voice_path):
        segments.append({"type": "record", "data": {"file": _safe_file_uri(voice_path)}})
        # QQ 语音通常独立发送，如果有语音就不带长文本
        text = ""

    # 视频段 (QQ 视频需单独成条发送，不与长文本混拼)
    if video_path and os.path.exists(video_path):
        segments.append({"type": "video", "data": {"file": _safe_file_uri(video_path)}})
        text = ""

    if not _images_ok(text, image_path):
        return False
    if image_path:
        segments.append({"type": "image", "data": {"file": _safe_file_uri(image_path)}})

    # 解析文本中的 [图片:路径] 与 [表情:情绪/关键词] 语法
    if text:
        # 先将 [表情:xxx] / [meme:xxx] 动态解析为匹配的收藏表情包图片路径
        def _resolve_inline_meme(match):
            q = (match.group(1) or "").strip()
            try:
                import meme_vault
                picked = meme_vault.pick_meme(q, increment_use=True)
                if picked and os.path.exists(picked["path"]):
                    return f"[图片:{picked['path']}]"
            except Exception:
                pass
            return ""
        text = re.sub(r"\[(?:表情|meme):([^\]]+)\]", _resolve_inline_meme, text, flags=re.IGNORECASE)

        parts = re.split(r"\[图片:([^\]]+)\]", text)
        for i, part in enumerate(parts):
            if i % 2 == 1:
                p_path = part.strip()
                if not _images_ok("", p_path):
                    return False
                segments.append({"type": "image", "data": {"file": _safe_file_uri(p_path)}})
            else:
                if part:
                    segments.append({"type": "text", "data": {"text": part}})

    if not segments:
        return False

    payload = {
        "message_type": "group" if chat_type == "group" else "private",
        "message": segments,
    }
    if chat_type == "group":
        payload["group_id"] = int(target_id)
    else:
        payload["user_id"] = int(target_id)

    timeout = 90 if video_path else (40 if image_path else 15)
    if can_send is not None and not can_send():
        return None
    res = _post_json(f"{onebot_api}/send_msg", payload, timeout=timeout)
    if res.get("status") == "ok":
        msg_id = (res.get("data") or {}).get("message_id")
        print(f"[星辉亲口发送 · QQ] -> {chat_type}:{target_id} 成功 (message_id={msg_id})")
        return True
    else:
        # 若带图片/视频时因 NTEvent 监听超时，自动重试 1 次
        if (image_path or video_path) and ("Timeout" in str(res) or res.get("retcode") == 200):
            print("[星辉发声提示 · QQ] 媒体首次上传触发 NTEvent 延迟，正在自动重试 1 次...")
            time.sleep(1.0)
            if can_send is not None and not can_send():
                return None
            res = _post_json(f"{onebot_api}/send_msg", payload, timeout=90 if video_path else 45)
            if res.get("status") == "ok":
                msg_id = (res.get("data") or {}).get("message_id")
                print(f"[星辉亲口发送 · QQ] -> {chat_type}:{target_id} 重试发送成功 (message_id={msg_id})")
                return True
        print(f"[星辉发声失败 · QQ] 返回: {res}")
        return False


def _destiff(text: str) -> str:
    """群聊去书面语：只换明显的书面/客服腔，不改意思、不删信息。"""
    if not text:
        return text
    pairs = (
        ("此外", "还有"), ("因此", "所以"), ("然而", "不过"), ("综上", "反正"),
        ("首先", "先说"), ("其次", "再"), ("值得一提", "对了"),
        ("建议您", "要不"), ("建议你", "要不"), ("可以尝试", "试试"),
        ("如需", "要的话"), ("请稍等", "等一下"), ("已完成", "搞完了"),
        ("正在处理", "在弄了"), ("敬请期待", "等着看"),
        ("作为一个 AI", "我"), ("作为一个AI", "我"),
        ("我的理解是", "我觉着"), ("根据我的分析", "我看"),
        ("以下是", "这几个"), ("总体来说", "总的来说"),
        ("非常", "挺"), ("较为", "有点"), ("进行一个", ""),
    )
    out = text
    for a, b in pairs:
        out = out.replace(a, b)
    out = out.replace("综上所述", "反正")
    return out


def _check_pre_speak_intercept(cfg: dict, route_key: str, chat_type: str, target_id: int, allow_intercept: bool = True, no_intercept: bool = False) -> dict:
    """发声前毫秒级询问 QQ 听觉神经 (:8100/internal/pre_speak_check)，
    若大脑思考期间对方追发了新消息，则刹车暂缓本次发送并将新消息喂回当前思考轮！
    本机端口不通或异常时一律静默降级放行，绝不阻塞正常发言。
    """
    if no_intercept:
        return {"intercept": False}
    port = int(cfg.get("qq_webhook_port", 8100))
    url = f"http://127.0.0.1:{port}/internal/pre_speak_check"
    caller_cid = str(os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    try:
        res = _post_json(
            url,
            {
                "route_key": route_key,
                "chat_type": chat_type,
                "target_id": int(target_id),
                "allow_intercept": bool(allow_intercept),
                "no_intercept": bool(no_intercept),
                "caller_cid": caller_cid,
                "supports_ack": True,
            },
            timeout=15,
        )
        return res if isinstance(res, dict) else {"intercept": False}
    except Exception:
        return {"intercept": False}


def send_qq(chat_type: str, target_id: int, text: str, at_qq: int | str | None = None, reply_id: int | None = None, image_path: str | None = None, is_tts: bool = False, voice_path: str | None = None, sing_audio: str | None = None, meme_query: str | None = None, style: str | None = None, video_path: str | None = None, file_path: str | None = None, speaker: str | None = None, no_intercept: bool = False, source_ids: list[int] | None = None) -> bool:
    _route_key = f"{'group' if chat_type == 'group' else 'private'}_{target_id}"
    # 原消息编号仅用于取消，不生成引用气泡。后续分段、附件和重试共用同一组编号。
    origin_ids = {int(mid) for mid in (source_ids or []) if mid}
    if reply_id:
        origin_ids.add(int(reply_id))

    def _finish_own_task() -> None:
        # 后台提醒、早报和主动问候均无任务归属，不触碰当前对话的任务锁。
        if origin_ids and not no_intercept:
            clear_active_task(source_ids=origin_ids, route_key=_route_key)

    def _can_send() -> bool:
        cfg = xc.config(required=True)
        allowed = xc.group_allowed if chat_type == "group" else xc.private_allowed
        if not allowed(cfg, target_id):
            print("目标不在允许范围或已暂停")
            return False
        if any(is_message_recalled(mid) for mid in origin_ids):
            print("[星辉发声拦截] 原消息已撤回，取消尚未发出的内容。")
            return False
        try:
            import recall_gate
            gated, left = recall_gate.blocked(_route_key)
        except Exception:
            gated, left = False, 0
        if gated:
            print(f"[星辉发声拦截] {_route_key} 撤回保护还剩 {left} 秒，取消发送。")
            return False
        return True

    if not _can_send():
        return False

    cfg = load_brain_config()
    onebot_api = xc.onebot_url(cfg).rstrip("/")

    # 发声前刹车校验：仅拦截日常文本/TTS/表情回复；已生成的图片/视频/文件/翻唱成品不阻断发送
    _is_heavy_media = bool(sing_audio or video_path or file_path or voice_path or image_path)
    _allow_intercept = (not no_intercept) and (not _is_heavy_media)
    _chk = _check_pre_speak_intercept(cfg, _route_key, chat_type, target_id, allow_intercept=_allow_intercept, no_intercept=no_intercept)
    if _chk.get("defer"):
        print("[星辉发声拦截] 该会话正在合并追发消息，暂缓本次发送。")
        return False
    if not origin_ids or _chk.get("intercept"):
        origin_ids.update(int(mid) for mid in (_chk.get("source_ids") or []) if mid)
    if _chk.get("intercept"):
        _cnt = int(_chk.get("count") or 1)
        _ic = int(_chk.get("intercept_count") or 1)
        _imax = int(_chk.get("max_intercepts") or 2)
        _fmt = str(_chk.get("formatted") or "").strip()
        _imgs = _chk.get("images") or []
        print(f"[星辉发声前刹车 · 思考中途收到新消息，本次发送已暂缓（未发往 QQ）]")
        print(f"就在你思考并准备发出刚才那条回复前，对方又发来了 {_cnt} 条新消息（本轮第 {_ic}/{_imax} 次合流）：")
        if _fmt:
            print(_fmt)
        if _imgs:
            print("附带图片文件 (请先用 read_file 查看图片内容再合并回复):")
            for _ip in _imgs:
                print(f"  - {_ip}")
        if origin_ids:
            print("重新发送时保留下列撤回校验参数（不产生引用气泡）：" +
                  " ".join(f"--source-id {mid}" for mid in sorted(origin_ids)))
        print(">>> 请把追发消息和原话题合并思考，再调用 speak.py 回复，如无需回复则保持静默。", flush=True)
        # 输出成功才确认领取。确认丢失时，服务端保留追发消息供兜底处理。
        receipt = _chk.get("receipt")
        if receipt:
            try:
                port = int(cfg.get("qq_webhook_port", 8100))
                _post_json(f"http://127.0.0.1:{port}/internal/pre_speak_ack",
                           {"route_key": _route_key, "receipt": receipt}, timeout=2)
            except Exception:
                print("[发声提示] 合流确认未完成，等待服务端核对。")
        return False
    if int(_chk.get("pending_count") or 0) > 0:
        print(f"[发声提示] 发送期间另有 {int(_chk['pending_count'])} 条新消息已排队，本条发出后系统会自动送入下一轮处理。")

    if not _can_send():
        return False

    def _send_part(body: str, **kwargs) -> bool | None:
        return _send_single_qq_msg(onebot_api, chat_type, target_id, body, can_send=_can_send, **kwargs)

    # 统一安全与隐私防线（群聊 + 非主人私聊全覆盖，同时保护语音 TTS 与文字发言）
    _ch = "qq_group" if chat_type == "group" else "qq_private"
    _guard_res = sanitize_public_text(text, channel=_ch, target_id=target_id)
    if _guard_res.blocked:
        print(_guard_res.block_reason or "内容规则禁止发送")
        return False
    if _guard_res.triggered:
        print(f"[安全闸门 · {_ch}] 触发自动净化: {', '.join(_guard_res.triggered)}")
        text = _guard_res.text

    # 若指定了 --meme 且未显式指定 --image，则从表情包收藏库自动挑选最贴合情绪的表情包
    if meme_query and not image_path:
        try:
            import meme_vault
            picked = meme_vault.pick_meme(meme_query, increment_use=True)
            if picked and os.path.exists(picked["path"]):
                image_path = picked["path"]
                print(f"[表情包选取] 匹配关键词 '{meme_query}' -> {os.path.basename(image_path)}")
            else:
                print(f"[表情包选取] 未在收藏库找到匹配 '{meme_query}' 的表情包，继续纯文本发送")
        except Exception as e:
            print(f"[表情包选取异常] {e}")

    # Check the entire message before the first fragment, including inline image paths.
    if not _images_ok(text, image_path):
        _finish_own_task()
        return False

    # 唱歌翻唱模式（女声音源优先 + 剥离/转换质量门控；按主人指示默认直发高音质立体声文件包，绝不走QQ语音条24k压损）
    file_display_name: str | None = None
    if sing_audio:
        try:
            sing_song_script = os.path.join(os.path.dirname(__file__), "sing_song.py")
            cmd = [sys.executable, sing_song_script, sing_audio]
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
            for line in (res.stdout or "").splitlines():
                if ("成功]" in line) and ":" in line:
                    sing_res_mp3 = line.split(":", 1)[1].strip()
                    if os.path.exists(sing_res_mp3):
                        file_path = sing_res_mp3
                        raw_title = os.path.splitext(os.path.basename(sing_audio))[0] if os.path.exists(sing_audio) else str(sing_audio)
                        safe_title = re.sub(r'[\\/:*?"<>|\s]+', "_", raw_title).strip("_") or "翻唱"
                        ext = os.path.splitext(sing_res_mp3)[1] or ".mp3"
                        file_display_name = f"星辉_{safe_title}_无损立体声{ext}"
                        break
            if not file_path:
                print(f"[唱歌流水线未产出文件] stdout={(res.stdout or '')[-300:]!r} stderr={(res.stderr or '')[-300:]!r}")
                if not (text and text.strip()):
                    _finish_own_task()
                    sys.exit(1)
        except Exception as e:
            print(f"[唱歌流水线异常] {e}")
            if not (text and text.strip()):
                _finish_own_task()
                sys.exit(1)

    # 如果指定 TTS 或直接发送语音
    if is_tts:
        v_file = _generate_tts_audio(text, style=style, speaker=speaker)
        if v_file:
            _is_owner_task = (chat_type == "private" and str(target_id) == str(cfg.get("owner_qq")))
            try:
                import life_rhythm as _lr_pre
                if not _is_owner_task:
                    _is_owner_task = _lr_pre._is_owner_initiated_task()
            except Exception:
                pass
            ok = _send_part("", at_qq=at_qq, reply_id=reply_id, voice_path=v_file)
            if ok is None:
                return False
            _finish_own_task()
            if ok:
                try:
                    import life_rhythm as _lr
                    _e_res = _lr.consume_energy("voice", detail=(text or "")[:20], is_owner=_is_owner_task)
                    if _e_res.get("owner_exempt"):
                        print(f"[精力免扣] 主人指令免扣精力 -> 精力 {_e_res['energy']}/{_e_res['energy_cap']}（{_e_res['energy_label']}）")
                    else:
                        print(f"[精力消耗] {_e_res['label']}-{_e_res['cost']} -> 精力 {_e_res['energy']}/{_e_res['energy_cap']}（{_e_res['energy_label']}）")
                except Exception:
                    pass
            if not ok:
                sys.exit(1)
            return True
        else:
            print("[TTS失败] 退回文字发送")

    if voice_path:
        _is_owner_task = (chat_type == "private" and str(target_id) == str(cfg.get("owner_qq")))
        try:
            import life_rhythm as _lr_pre
            if not _is_owner_task:
                _is_owner_task = _lr_pre._is_owner_initiated_task()
        except Exception:
            pass
        ok = _send_part("", at_qq=at_qq, reply_id=reply_id, voice_path=voice_path)
        if ok is None:
            return False
        _finish_own_task()
        if ok:
            try:
                import life_rhythm as _lr
                _act = "sing" if sing_audio else "voice"
                _e_res = _lr.consume_energy(_act, detail=(sing_audio or "")[:20], is_owner=_is_owner_task)
                if _e_res.get("owner_exempt"):
                    print(f"[精力免扣] 主人指令免扣精力 -> 精力 {_e_res['energy']}/{_e_res['energy_cap']}（{_e_res['energy_label']}）")
                else:
                    print(f"[精力消耗] {_e_res['label']}-{_e_res['cost']} -> 精力 {_e_res['energy']}/{_e_res['energy_cap']}（{_e_res['energy_label']}）")
            except Exception:
                pass
        if not ok:
            sys.exit(1)
        return True

    if video_path:
        if text and text.strip():
            if _send_part(text.strip(), at_qq=at_qq, reply_id=reply_id) is None:
                return False
            time.sleep(0.8)
        ok = _send_part("", video_path=video_path)
        if ok is None:
            return False
        _finish_own_task()
        if not ok:
            sys.exit(1)
        return True

    if file_path:
        abs_fp = os.path.abspath(file_path)
        if not os.path.exists(abs_fp):
            print(f"[星辉发文件失败 · QQ] 文件不存在: {abs_fp}")
            _finish_own_task()
            sys.exit(1)
        if text and text.strip():
            if _send_part(text.strip(), at_qq=at_qq, reply_id=reply_id) is None:
                return False
            time.sleep(0.6)
        fname = file_display_name or os.path.basename(abs_fp)
        upload_fp, safe_fname = _safe_upload_file(abs_fp, fname)
        if not _can_send():
            return False
        if chat_type == "group":
            f_res = _post_json(f"{onebot_api}/upload_group_file", {"group_id": int(target_id), "file": upload_fp, "name": safe_fname}, timeout=90)
        else:
            f_res = _post_json(f"{onebot_api}/upload_private_file", {"user_id": int(target_id), "file": upload_fp, "name": safe_fname}, timeout=90)
        _finish_own_task()
        if f_res.get("status") == "ok" or f_res.get("retcode") == 0:
            print(f"[星辉亲口传文件 · QQ] -> {chat_type}:{target_id} 成功 ({fname})")
            if sing_audio:
                _is_owner_task = (chat_type == "private" and str(target_id) == str(cfg.get("owner_qq")))
                try:
                    import life_rhythm as _lr_pre
                    if not _is_owner_task:
                        _is_owner_task = _lr_pre._is_owner_initiated_task()
                except Exception:
                    pass
                try:
                    import life_rhythm as _lr
                    _e_res = _lr.consume_energy("sing", detail=(sing_audio or "")[:20], is_owner=_is_owner_task)
                    if _e_res.get("owner_exempt"):
                        print(f"[精力免扣] 主人指令免扣精力 -> 精力 {_e_res['energy']}/{_e_res['energy_cap']}（{_e_res['energy_label']}）")
                    else:
                        print(f"[精力消耗] {_e_res['label']}-{_e_res['cost']} -> 精力 {_e_res['energy']}/{_e_res['energy_cap']}（{_e_res['energy_label']}）")
                except Exception:
                    pass
            return True
        print(f"[星辉发文件失败 · QQ] 返回: {f_res}")
        sys.exit(1)

    # 碎片化多段发送 (支持以 ||| 分割真人短句，群聊严格限制最多 2 段连发，少发一点防刷屏风控)
    if chat_type == "group":
        text = _destiff(text)
    raw_splits = [t.strip() for t in text.split("|||") if t.strip()] or [text]
    if chat_type == "group" and len(raw_splits) > 2:
        # 超过 2 段时，第 1 段保留，后续段自然合并成第 2 段，严格避免刷屏与风控
        sub_texts = [raw_splits[0], " ".join(raw_splits[1:])]
    else:
        sub_texts = raw_splits

    for idx, sub_t in enumerate(sub_texts):
        # 仅第一段带 reply 和 at，后续短句像真人一样自然跟评
        curr_reply = reply_id if idx == 0 else None
        curr_at = at_qq if idx == 0 else None
        curr_img = image_path if idx == 0 else None

        ok = _send_part(sub_t, at_qq=curr_at, reply_id=curr_reply, image_path=curr_img)
        if ok is None:
            return False
        if not ok:
            sys.exit(1)

        # 真人打字延迟：多段之间停顿 1.0~1.8 秒
        if idx < len(sub_texts) - 1:
            time.sleep(random.uniform(1.0, 1.8))

    if chat_type == "group":
        try:
            speak_record_file = os.path.join(xc.DATA, "last_bot_speak.json")
            os.makedirs(os.path.dirname(speak_record_file), exist_ok=True)
            all_records = {}
            if os.path.exists(speak_record_file):
                try:
                    with open(speak_record_file, "r", encoding="utf-8") as rf:
                        loaded = json.load(rf)
                    if isinstance(loaded, dict):
                        if "group_id" in loaded:
                            all_records[str(loaded["group_id"])] = loaded
                        else:
                            all_records = loaded
                except Exception:
                    all_records = {}
            all_records[str(int(target_id))] = {
                "group_id": int(target_id),
                "reply_id": reply_id,
                "at_qq": at_qq,
                "ts": time.time(),
            }
            with open(speak_record_file, "w", encoding="utf-8") as wf:
                json.dump(all_records, wf, ensure_ascii=False)
        except Exception:
            pass

    _finish_own_task()
    return True


def send_douyin(target_name: str, text: str):
    # 抖音统一安全与防风控守卫（严禁“主人”+ 硬件/系统内幕/隐私全量脱敏）
    # Manual sends have no verified platform ID. Apply the ordinary contact wording.
    _guard_res = sanitize_public_text(text, channel="douyin", target_name=target_name)
    if _guard_res.blocked or not _guard_res.text.strip():
        sys.exit(_guard_res.block_reason or "内容规则禁止发送或净化后无文字")
    if _guard_res.triggered:
        print(f"[安全闸门 · 抖音] 触发自动净化: {', '.join(_guard_res.triggered)}")
        text = _guard_res.text

    cfg = load_brain_config()
    if not cfg.get("enable_douyin") or target_name != cfg.get("owner_douyin_name"):
        sys.exit("未开放该抖音收件人")
    port = cfg.get("douyin_api_port", 8081)
    url = f"http://127.0.0.1:{port}/send"
    res = _post_json(url, {"target": target_name, "text": text}, timeout=35)
    if res.get("ok"):
        print(f"[星辉亲口发送 · 抖音] -> {target_name} 成功！")
    else:
        print(f"[星辉发声失败 · 抖音] 返回: {res}")
        sys.exit(1)



def send_bilibili(action: str, target: str, text: str, extra: dict | None = None):
    extra = extra or {}
    cfg = load_brain_config()
    if not cfg.get("enable_bilibili"):
        sys.exit("未开启 B 站接入")
    if action == "private" and not xc.bili_allowed(cfg, target):
        sys.exit("未开放该 B 站收件人")
    if action != "private" and not cfg.get("enable_bilibili_public_actions"):
        sys.exit("未开放 B 站公开操作")

    # B站全场景统一安全与防风控守卫
    _guard_res = sanitize_public_text(text, channel="bilibili", target_id=target)
    if _guard_res.blocked or not _guard_res.text.strip():
        sys.exit(_guard_res.block_reason or "内容规则禁止发送或净化后无文字")
    if _guard_res.triggered:
        print(f"[安全闸门 · B站] 触发自动净化: {', '.join(_guard_res.triggered)}")
        text = _guard_res.text

    port = cfg.get("bilibili_api_port", 8082)
    url = f"http://127.0.0.1:{port}/send_{action}"

    payload = {"action": action, "text": text}
    if action == "private":
        payload["target_uid"] = target
    elif action == "dynamic":
        pass
    elif action == "comment":
        payload["oid"] = target
        payload["type"] = extra.get("type", 1)
        payload["root"] = extra.get("root", 0)
        payload["parent"] = extra.get("parent", 0)
    elif action == "danmaku":
        payload["room_id"] = target

    res = _post_json(url, payload, timeout=35)
    if res.get("ok"):
        print(f"[星辉亲口发声 · B站] {action} -> {target or ''} 成功喵！")
    else:
        print(f"[星辉发声失败 · B站] 返回: {res}")
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="星辉本体发声工具")
    sub = parser.add_subparsers(dest="platform", required=True)

    p_qq = sub.add_parser("qq")
    p_qq.add_argument("chat_type", choices=["private", "group"])
    p_qq.add_argument("target_id", type=int)
    p_qq.add_argument("text", type=str, nargs="?", default="")
    p_qq.add_argument("--at", type=str, default=None, help="群聊 @ 对象：QQ号 或 'all'（艾特全体成员）")
    p_qq.add_argument("--reply", type=int, default=None)
    p_qq.add_argument("--source-id", action="append", type=int, default=[], help="原消息 ID，仅用于撤回校验，可重复指定")
    p_qq.add_argument("--image", type=str, default=None)
    p_qq.add_argument("--meme", type=str, default=None, help="从收藏库按情绪/关键词挑选表情包发送")
    p_qq.add_argument("--tts", action="store_true", help="转换为语音发送")
    p_qq.add_argument("--style", type=str, default=None, choices=["natural", "playful", "gentle", "tsundere", "sad", "shy", "surprised", "lazy", "angry"], help="语音情绪预设（留空则根据文本自动识别日常 9 维情绪）")
    p_qq.add_argument("--speaker", type=str, default=None, help="指定声线（如 march7/三月七、hanabi/花火，留空读 voice_engine.json 默认值）")
    p_qq.add_argument("--voice", type=str, nargs="?", const="__TTS__", default=None, help="不带参数时转为TTS语音发送；带路径时发送指定音频文件")
    p_qq.add_argument("--audio", type=str, default=None, help="发送指定音频文件路径（同 --voice <路径>）")
    p_qq.add_argument("--sing", type=str, default=None, help="唱歌模式：输入歌名或音频路径，自动优先女声音源+质量门控回退")
    p_qq.add_argument("--video", type=str, default=None, help="发送指定本地 mp4 视频文件路径")
    p_qq.add_argument("--file", type=str, default=None, help="发送指定本地文档/压缩包等文件（群文件或私聊文件）")
    p_qq.add_argument("--mood", type=int, default=0, help="星辉自主语境感知的心情微调 (-10~+10，日常小波动建议 -3~+3)")
    p_qq.add_argument("--emotion", type=str, default="", help="星辉当下任意自由心境词（带 2.5~4 小时有效期，不限种类）")
    p_qq.add_argument("--undercurrent", type=str, default="", help="星辉当下底层的复合/矛盾小情绪暗涌（4~6 小时有效期）")
    p_qq.add_argument("--anxiety", type=int, default=0, help="星辉自主感知的不安/焦虑微调 (-10~+10)")
    p_qq.add_argument("--worry", type=str, default="", help="悄悄记进跨天心事本的一句在意的小心事")
    p_qq.add_argument("--aff", type=int, default=0, help="星辉自主语境感知的群友好感度微调 (-3~+3)")
    p_qq.add_argument("--aff-uid", type=int, default=None, help="好感度/印象微调的目标群友QQ号")
    p_qq.add_argument("--impression", type=str, default="", help="随对话轮次渐进更新对该群友的印象（需配合 --aff-uid 或私聊默认对象）")
    p_qq.add_argument("--mood-reason", type=str, default="", help="情绪/好感变化的简短原因")
    p_qq.add_argument("--no-intercept", action="store_true", help="跳过发声前思考中插话刹车校验，直接强制发送")

    p_dy = sub.add_parser("douyin")
    p_dy.add_argument("target_name", type=str)
    p_dy.add_argument("text", type=str)

    p_poke = sub.add_parser("poke")
    p_poke.add_argument("chat_type", choices=["private", "group"])
    p_poke.add_argument("target_id", type=int)
    p_poke.add_argument("--group", type=int, default=None)

    p_remind = sub.add_parser("remind")
    p_remind.add_argument("action", nargs="?", default="add", choices=["add", "list", "del", "briefing"])
    p_remind.add_argument("--at", type=str, default="", help="提醒时间：'YYYY-MM-DD HH:MM'、'18:30' 或 '明天 08:00'")
    p_remind.add_argument("--text", type=str, default="", help="到点要说的话")
    p_remind.add_argument("--id", dest="remind_id", type=int, default=0, help="删除指定提醒 ID")
    p_remind.add_argument("--repeat", type=str, default="none", choices=["none", "daily", "weekdays", "weekly", "monthly"], help="周期重复模式")
    p_remind.add_argument("--target", type=int, default=None, help="发给谁（默认主人）")
    p_remind.add_argument("--chat-type", dest="chat_type", default="private", choices=["private", "group"])
    p_remind.add_argument("--tts", action="store_true", help="到点用语音念")
    p_remind.add_argument("--at-all", dest="at_all", action="store_true", help="群聊提醒时艾特全体成员")

    p_bili = sub.add_parser("bilibili")
    p_bili.add_argument("bili_action", choices=["private", "dynamic", "comment", "danmaku"], help="动作类型")
    p_bili.add_argument("target", type=str, nargs="?", default="", help="目标UID/OID/房间号")
    p_bili.add_argument("text", type=str, help="发送文本内容")
    p_bili.add_argument("--type", type=int, default=1, help="评论类型: 1视频, 11/17动态")
    p_bili.add_argument("--root", type=int, default=0, help="根评论ID")
    p_bili.add_argument("--parent", type=int, default=0, help="父评论ID")

    p_strike = sub.add_parser("friend-strike")
    p_strike.add_argument("target_id", type=int, help="目标好友QQ号")
    p_strike.add_argument("--weight", type=int, default=2, help="本次违规权重 1~8（满分8分删好友拉黑）")
    p_strike.add_argument("--reason", type=str, default="不当言行", help="违规原因简述")
    p_strike.add_argument("--notice", type=str, default="", help="触发删好友前可选发给对方的最后一句提示")
    p_strike.add_argument("--unban", action="store_true", help="解封黑名单并清零违规分")

    args = parser.parse_args()
    if args.platform == "remind":
        import reminder

        if args.action == "list":
            items = [i for i in reminder.list_all() if not i.get("done")]
            if not items:
                print("[提醒] 队列是空的")
            for i in items:
                rep = i.get("repeat", "none")
                rep_tag = f" [周期:{rep}]" if rep and rep != "none" else ""
                tts_tag = " [语音]" if i.get("tts") else ""
                print(f"[提醒#{i['id']}] {i['at_text']}{rep_tag}{tts_tag} -> {i['text']}（{i['chat_type']}:{i['target']}）")
            return
        if args.action == "del":
            if not args.remind_id:
                print("[提醒失败] 需要 --id <提醒ID>")
                return
            ok = reminder.delete(args.remind_id)
            print(f"[提醒删除] id={args.remind_id} -> {'成功' if ok else '未找到'}")
            return
        if args.action == "briefing":
            import reminder_daemon
            ok = reminder_daemon.maybe_send_morning_briefing(force=True)
            print(f"[早报发送] -> {'成功' if ok else '失败'}")
            return
        target = args.target or int(load_brain_config()["owner_qq"])
        if not args.at or not args.text.strip():
            print("[提醒失败] 需要 --at 和 --text")
            return
        item = reminder.add(args.text, args.at, target, args.chat_type, args.tts, at_all=args.at_all, repeat=args.repeat)
        if not item:
            print("[提醒失败] 时间解析不了，或者已经过去了")
            return
        print(f"[提醒已记下#{item['id']}] {item['at_text']} (repeat={item.get('repeat', 'none')}) -> {item['text']}")
        return
    if args.platform == "friend-strike":
        import life_rhythm

        cfg = load_brain_config()
        owner_qq = int(cfg.get("owner_qq", 0))
        onebot_api = xc.onebot_url(cfg).rstrip("/")

        if args.unban:
            ok = life_rhythm.unblacklist_friend(args.target_id)
            print(f"[好友解封] QQ {args.target_id} -> {'已解封并清零违规分' if ok else '未找到记录'}")
            return

        res = life_rhythm.record_friend_violation(
            user_id=args.target_id,
            weight=args.weight,
            reason=args.reason,
            owner_qq=owner_qq,
        )
        if res.get("exempt"):
            print(f"[好友风控] QQ {args.target_id} 为最高权限主人，永久豁免")
            return

        action = res["action"]
        total = res["total_score"]
        max_s = res["max_score"]
        print(f"[好友风控计分] QQ {args.target_id} +{res['weight']}分 -> 累计 {total}/{max_s}分 | 档位={action} | 原因={res['reason']}")

        if action == "delete":
            if args.notice.strip():
                try:
                    _post_json(f"{onebot_api}/send_private_msg", {"user_id": int(args.target_id), "message": args.notice.strip()}, timeout=8)
                except Exception:
                    pass
            del_res = _post_json(f"{onebot_api}/delete_friend", {"user_id": int(args.target_id)}, timeout=10)
            del_ok = del_res.get("status") == "ok" or del_res.get("retcode") == 0
            print(f"[好友风控删友] delete_friend({args.target_id}) -> {'成功' if del_ok else del_res} | 已开启3天冷却期（群聊不受影响）")
            report = (
                f"主人报备一下：好友 {res['nickname']} ({args.target_id}) 违规分已满 {total}/{max_s} 分（本次原因：{res['reason']}），"
                f"我已{'把对方删好友' if del_ok else '尝试删好友（请留意）'}并设了 3 天加好友冷却期（不拉黑、群聊照常不受影响）"
            )
            try:
                _post_json(f"{onebot_api}/send_private_msg", {"user_id": owner_qq, "message": report}, timeout=10)
            except Exception as _e:
                print(f"[报备主人失败] {_e}")
        return

    if args.platform == "poke":
        cfg = load_brain_config()
        onebot_api = xc.onebot_url(cfg).rstrip("/")
        payload = {"user_id": int(args.target_id)}
        if args.chat_type == "group" and args.group:
            payload["group_id"] = int(args.group)
        res = _post_json(f"{onebot_api}/send_poke", payload, timeout=10)
        if res.get("status") == "ok":
            print(f"[星辉亲口戳回] -> {args.target_id} 成功！")
        else:
            print(f"[星辉戳回失败] 返回: {res}")
        return

    msg_text = sys.stdin.read().strip() if args.text == "-" else args.text
    if args.platform == "qq":
        eff_tts = bool(args.tts or args.voice == "__TTS__")
        eff_voice_path = args.audio or (None if args.voice in (None, "__TTS__") else args.voice)
        eff_style = args.style or _infer_style_from_emotion(getattr(args, "emotion", None)) or _infer_style_from_text(msg_text)
        sent_ok = send_qq(args.chat_type, args.target_id, msg_text, at_qq=args.at, reply_id=args.reply, image_path=args.image, is_tts=eff_tts, voice_path=eff_voice_path, sing_audio=args.sing, meme_query=args.meme, style=eff_style, video_path=args.video, file_path=args.file, speaker=args.speaker, no_intercept=getattr(args, "no_intercept", False), source_ids=args.source_id)
        if not sent_ok:
            sys.exit(3)  # 撤回、取消或暂缓，不能当作送达。
        try:
            import chat_archive as _ca_out
            _ca_route = f"{'group' if args.chat_type == 'group' else 'private'}_{int(args.target_id)}"
            if msg_text and msg_text.strip():
                _ca_out.archive_message(route_key=_ca_route, sender_name="星辉", content=msg_text, role="assistant")
            _media_items = []
            if args.file:
                _media_items.append(("file", str(args.file)))
            if args.image:
                _media_items.append(("image", str(args.image)))
            if args.video:
                _media_items.append(("video", str(args.video)))
            if eff_voice_path:
                _media_items.append(("voice", str(eff_voice_path)))
            if args.sing:
                _media_items.append(("sing", str(args.sing)))
            for _mtype, _mpath in _media_items:
                _ca_out.archive_event(
                    kind=f"{_mtype}_send",
                    title=os.path.basename(_mpath) or _mpath,
                    content=f"发送{_mtype}: {_mpath} | 附言: {(msg_text or '')[:300]}",
                    route_key=_ca_route,
                    meta={"type": _mtype, "path": _mpath, "target_id": str(args.target_id)},
                )
        except Exception:
            pass
        if args.mood or args.aff or args.emotion or args.anxiety or args.worry or getattr(args, "undercurrent", ""):
            try:
                import life_rhythm
                target_uid = args.aff_uid if args.aff_uid is not None else (args.target_id if args.chat_type == "private" else None)
                emo_res = life_rhythm.record_autonomous_emotion(
                    mood_delta=args.mood,
                    aff_delta=args.aff,
                    user_id=target_uid,
                    reason=args.mood_reason,
                    emotion=args.emotion,
                    anxiety_delta=args.anxiety,
                    worry=args.worry,
                    undercurrent=getattr(args, "undercurrent", ""),
                )
                print(
                    f"[自主情绪落盘] 心情={emo_res['mood']}/100 ({emo_res['mood_label']}) | 不安={emo_res['anxiety']}/100 | 孤单={emo_res['loneliness']}/100"
                    + (f" | 目标好感={emo_res['affinity']}/100" if emo_res.get("affinity") is not None else "")
                )
            except Exception as emo_err:
                print(f"[自主情绪落盘跳过] {emo_err}")
        if getattr(args, "impression", "").strip():
            try:
                import life_rhythm
                imp_uid = args.aff_uid if args.aff_uid is not None else (args.target_id if args.chat_type == "private" else None)
                if imp_uid is not None:
                    imp_res = life_rhythm.update_member_impression(imp_uid, args.impression)
                    if imp_res.get("ok"):
                        print(
                            f"[渐进印象落盘] QQ={imp_uid} ({imp_res['stage']} · 第{imp_res['interactions']}轮) -> {imp_res['traits']}"
                        )
            except Exception as imp_err:
                print(f"[渐进印象落盘跳过] {imp_err}")
    elif args.platform == "douyin":
        send_douyin(args.target_name, msg_text)
    elif args.platform == "bilibili":
        extra = {"type": getattr(args, "type", 1), "root": getattr(args, "root", 0), "parent": getattr(args, "parent", 0)}
        send_bilibili(args.bili_action, args.target, msg_text, extra=extra)


if __name__ == "__main__":
    main()
