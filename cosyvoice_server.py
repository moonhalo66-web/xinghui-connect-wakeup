# -*- coding: utf-8 -*-
r"""
CosyVoice3 发声服务（常驻，127.0.0.1:9881）
==========================================
给 speak.py / voice_engine.py 提供「一句话控情绪 + 厄什栗 12 轮音色微调」的克隆语音。
- 加载 Fun-CosyVoice3-0.5B-2512 + 厄什栗 Flow DiT LoRA 12 轮融合权重 (flow_eshili_e12.pt)。
- 自动从 data/eshili_ref_pool.json 按 style 挑选亲耳验收的零气口参考音，搭配 instruct2 控情绪。
- 单独用 CosyVoice 独立虚拟环境 启动，不污染主环境。
"""
from __future__ import annotations

import xh_config as xc

import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "cosyvoice3/repo")
MODEL_DIR = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "models/Fun-CosyVoice3-0.5B-2512")
FLOW_FT_PT = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "cosyvoice3/exp/eshili_flow/flow_eshili_e12.pt")
REF_POOL_JSON = str(xc.ROOT / "data/eshili_ref_pool.json")
DEFAULT_PROMPT_WAV = os.getenv("COSYVOICE_PROMPT_WAV", "")
DEFAULT_PROMPT_TEXT = "今天约您见面，是想和您讨论一下后续的案件调查方向。"
HOST = "127.0.0.1"
PORT = 9881

sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "third_party", "Matcha-TTS"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cosyvoice_server")

_model = None
_ref_pool = None
_lock = threading.Lock()
_last_used_ts = time.time()
_synth_count = 0
IDLE_UNLOAD_SEC = int(os.environ.get("COSYVOICE_IDLE_UNLOAD_SEC", "600"))
_server_ref = None


def _unload_model_locked(reason: str = "manual") -> bool:
    global _model
    if _model is None:
        return False
    try:
        import gc, torch
        del _model
        _model = None
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        log.info("unloaded CosyVoice3 model (%s) to release VRAM", reason)
        return True
    except Exception as exc:
        log.warning("unload warning (%s): %s", reason, exc)
        _model = None
        return True


def _idle_watchdog_loop():
    """超过 IDLE_UNLOAD_SEC 无语音请求时自动释放显存；下次 /tts 自动热加载。"""
    while True:
        time.sleep(30)
        if IDLE_UNLOAD_SEC <= 0:
            continue
        if _model is not None and (time.time() - _last_used_ts) >= IDLE_UNLOAD_SEC:
            if _lock.acquire(blocking=False):
                try:
                    if _model is not None and (time.time() - _last_used_ts) >= IDLE_UNLOAD_SEC:
                        _unload_model_locked(f"idle>{IDLE_UNLOAD_SEC}s")
                finally:
                    _lock.release()


def _load_ref_pool() -> dict:
    global _ref_pool
    if _ref_pool is not None:
        return _ref_pool
    try:
        if os.path.exists(REF_POOL_JSON):
            with open(REF_POOL_JSON, "r", encoding="utf-8") as f:
                _ref_pool = json.load(f)
                return _ref_pool
    except Exception as exc:
        log.warning("load ref pool failed: %s", exc)
    _ref_pool = {}
    return _ref_pool


def _pick_prompt_for_style(style: str, prompt_wav: str, prompt_text: str) -> tuple[str, str]:
    if prompt_wav and os.path.exists(prompt_wav):
        return prompt_wav, prompt_text
    pool = _load_ref_pool()
    key = (style or "natural").strip().lower()
    # 对于 instruct2 的日常/元气/傲娇，natural 干净参考音咬字最脆且不带原切片重气口；柔和/害羞/委屈/炸毛/惊讶匹配专属参考音
    ref_map = {
        "natural": "natural",
        "playful": "natural",
        "tsundere": "natural",
        "gentle": "gentle",
        "shy": "shy",
        "sad": "sad",
        "surprised": "surprised",
        "lazy": "lazy",
        "angry": "angry",
    }
    entry = pool.get(ref_map.get(key, "natural")) or pool.get("natural") or {}
    wav = entry.get("ref_audio") or DEFAULT_PROMPT_WAV
    txt = prompt_text or entry.get("prompt_text") or DEFAULT_PROMPT_TEXT
    if not os.path.exists(wav):
        wav = DEFAULT_PROMPT_WAV
    return wav, txt


def _load_model():
    global _model
    if _model is not None:
        return _model
    t0 = time.time()
    import torch
    from cosyvoice.cli.cosyvoice import AutoModel

    log.info("loading CosyVoice3 from %s ...", MODEL_DIR)
    model = AutoModel(model_dir=MODEL_DIR, load_trt=False, load_vllm=False, fp16=True)
    if os.path.exists(FLOW_FT_PT):
        sd = torch.load(FLOW_FT_PT, map_location="cpu", weights_only=True)
        model.model.flow.load_state_dict(sd, strict=True)
        model.model.flow.to(model.model.device)
        if model.fp16:
            model.model.flow.half()
        model.model.flow.eval()
        log.info("loaded fine-tuned eshili Flow DiT weights: %s", FLOW_FT_PT)
    else:
        log.warning("fine-tuned flow weights missing (%s), using base flow.pt", FLOW_FT_PT)
    _model = model
    log.info("model ready in %.1fs, sample_rate=%s", time.time() - t0, _model.sample_rate)
    return _model


def _text_weight(s: str) -> float:
    """估算文本发音等效权重（1 个汉字 ≈ 1.0，1 个英文词 ≈ 2.0，1 串数字 ≈ 1.5），用于把单次推理稳锁在 5~14 秒黄金区。"""
    if not s:
        return 0.0
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", s))
    en_words = len(re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", s))
    nums = len(re.findall(r"\d+(?:\.\d+)?", s))
    return cjk * 1.0 + en_words * 2.0 + nums * 1.5


def _has_speakable(s: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff\u3040-\u30ffA-Za-z0-9]", s or ""))


def _split_long_clause(clause: str, max_weight: float = 52.0) -> list[str]:
    """对单句超长排比（如满屏顿号/逗号的中英混读长句）按次级标点温柔拆段，避免单次推理超 20 秒飘移。"""
    if _text_weight(clause) <= max_weight:
        return [clause]
    parts = [p.strip() for p in re.findall(r"[^，,、：:]+[，,、：:]*", clause) if p.strip()]
    if len(parts) <= 1:
        # 极端无标点长串，按空格或定长硬拆
        tokens = re.findall(r"[A-Za-z0-9']+\s*|[\u4e00-\u9fff]|[^\s]", clause)
        out, cur = [], ""
        for tok in tokens:
            if cur and _text_weight(cur + tok) > max_weight:
                out.append(cur.strip())
                cur = tok
            else:
                cur += tok
        if cur.strip():
            out.append(cur.strip())
        return out

    out: list[str] = []
    cur = ""
    for p in parts:
        if cur and _text_weight(cur + p) > max_weight:
            out.append(cur.strip())
            cur = p
        else:
            cur += p
    if cur.strip():
        # 尾段太碎则尽量合并回上一段（只要不超安全上限 66）
        if out and _text_weight(cur) < 12.0 and _text_weight(out[-1] + cur) <= 66.0:
            out[-1] = (out[-1] + cur).strip()
        else:
            out.append(cur.strip())
    return out


def _split_cosy_segments(text: str, max_weight: float = 52.0) -> list[str]:
    """按句末标点与等效时长智能分段，把每段稳控在 CosyVoice3 + Flow DiT 5~14s 黄金舒适区内，杜绝长文本电音与复读。"""
    text = re.sub(r"\s+", " ", (text or "").strip())
    if not text:
        return []
    if _text_weight(text) <= max_weight:
        return [text]

    # 先按强句末标点切句（不误切英文小数点）
    raw_sents = [s.strip() for s in re.findall(r"[^。！？!?；;\n]+(?:[。！？!?；;\n]+|$)", text) if s.strip()]
    expanded: list[str] = []
    for sent in raw_sents:
        if not _has_speakable(sent):
            if expanded:
                expanded[-1] += sent
            continue
        expanded.extend(_split_long_clause(sent, max_weight=max_weight))

    # 合并相邻短句，既不切碎节奏，又严守每段 <= max_weight
    merged: list[str] = []
    for seg in expanded:
        if not _has_speakable(seg):
            continue
        if merged and _text_weight(merged[-1] + seg) <= max_weight:
            merged[-1] = merged[-1] + seg
        else:
            merged.append(seg)

    # 极短尾句并回前段（不超安全上限 66）
    if len(merged) >= 2 and _text_weight(merged[-1]) < 10.0 and _text_weight(merged[-2] + merged[-1]) <= 66.0:
        merged[-2] = merged[-2] + merged[-1]
        merged.pop()
    return merged or [text]


def _trim_and_fade(wav_1d, sr: int, is_first: bool, is_last: bool):
    """裁掉段首尾多余静音并加 10ms 平滑淡入淡出，彻底消除段间拼接爆音。"""
    import torch

    if wav_1d.numel() == 0:
        return wav_1d
    x = wav_1d.float()
    peak = float(x.abs().max().item())
    if peak < 1e-5:
        return x
    thresh = max(peak * 0.012, 0.004)
    idx = torch.nonzero(x.abs() > thresh, as_tuple=False).squeeze(-1)
    if idx.numel() > 0:
        lead_pad = int(sr * (0.025 if is_first else 0.018))
        tail_pad = int(sr * (0.060 if is_last else 0.035))
        s = max(0, int(idx[0].item()) - lead_pad)
        e = min(x.numel(), int(idx[-1].item()) + tail_pad)
        x = x[s:e]
    fade_n = min(int(sr * 0.010), x.numel() // 4)
    if fade_n > 1:
        ramp_in = torch.linspace(0.0, 1.0, fade_n, dtype=x.dtype, device=x.device)
        ramp_out = torch.linspace(1.0, 0.0, fade_n, dtype=x.dtype, device=x.device)
        x = x.clone()
        x[:fade_n] *= ramp_in
        x[-fade_n:] *= ramp_out
    return x


def _infer_segment(model, seg_text: str, instruct: str, eff_ptxt: str, eff_wav: str, eff_speed: float, text_frontend: bool):
    import torch

    chunks = []
    if instruct:
        gen = model.inference_instruct2(
            seg_text, instruct, eff_wav, stream=False, speed=eff_speed, text_frontend=text_frontend
        )
    else:
        gen = model.inference_zero_shot(
            seg_text, eff_ptxt, eff_wav, stream=False, speed=eff_speed, text_frontend=text_frontend
        )
    for out in gen:
        chunks.append(out["tts_speech"])
    if not chunks:
        raise RuntimeError("no audio generated")
    return torch.cat(chunks, dim=1)


def _synth(
    text: str,
    instruct: str,
    prompt_wav: str,
    speed: float,
    text_frontend: bool = False,
    prompt_text: str = "",
    style: str = "natural",
) -> bytes:
    import torch
    import torchaudio

    model = _load_model()
    eff_wav, eff_ptxt = _pick_prompt_for_style(style, prompt_wav, prompt_text)
    instruct = (instruct or "").strip()
    eff_ptxt = (eff_ptxt or "").strip()

    if instruct and "<|endofprompt|>" not in instruct:
        if not instruct.startswith("You are a helpful assistant."):
            instruct = "You are a helpful assistant. " + instruct
        instruct = instruct + "<|endofprompt|>"
    if not instruct:
        if not eff_ptxt:
            eff_ptxt = DEFAULT_PROMPT_TEXT
        if "<|endofprompt|>" not in eff_ptxt:
            eff_ptxt = "You are a helpful assistant.<|endofprompt|>" + eff_ptxt

    # speed 接近 1.0 时直接锁死 1.0，彻底跳过底层 F.interpolate 频谱线性拉伸造成的金属糊味
    eff_speed = 1.0 if abs(speed - 1.0) < 0.015 else speed
    segments = _split_cosy_segments(text, max_weight=52.0)
    sr = int(model.sample_rate)

    with _lock:
        if len(segments) <= 1:
            speech = _infer_segment(model, segments[0], instruct, eff_ptxt, eff_wav, eff_speed, text_frontend)
        else:
            log.info("long text split into %d segments (total_weight=%.1f)", len(segments), _text_weight(text))
            assembled = []
            for idx, seg in enumerate(segments):
                seg_w = _text_weight(seg)
                max_ok_sec = max(13.0, seg_w * 0.42 + 6.5)
                seg_wav = None
                for attempt in range(2):
                    cand = _infer_segment(model, seg, instruct, eff_ptxt, eff_wav, eff_speed, text_frontend)
                    cand_sec = cand.shape[1] / float(sr)
                    seg_wav = cand
                    if cand_sec <= max_ok_sec:
                        break
                    log.warning(
                        "seg %d/%d abnormally long (%.1fs > %.1fs, weight=%.1f), retrying attempt %d: %r",
                        idx + 1, len(segments), cand_sec, max_ok_sec, seg_w, attempt + 1, seg[:30],
                    )
                wav_1d = _trim_and_fade(seg_wav[0].cpu(), sr, is_first=(idx == 0), is_last=(idx == len(segments) - 1))
                assembled.append(wav_1d)
                if idx < len(segments) - 1:
                    last_ch = seg.rstrip()[-1:]
                    gap_sec = 0.24 if last_ch in "。！？!?" else 0.13
                    assembled.append(torch.zeros(int(sr * gap_sec), dtype=wav_1d.dtype))
            speech = torch.cat(assembled, dim=0).unsqueeze(0)

    fd, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        torchaudio.save(tmp, speech, sr)
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.info("%s - %s", self.address_string(), fmt % args)

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/health"):
            idle_sec = round(max(0.0, time.time() - _last_used_ts), 1)
            self._send_json(200, {
                "ok": True,
                "loaded": _model is not None,
                "pid": os.getpid(),
                "model": MODEL_DIR,
                "flow_ft": FLOW_FT_PT if os.path.exists(FLOW_FT_PT) else None,
                "chunking": True,
                "idle_sec": idle_sec,
                "idle_unload_sec": IDLE_UNLOAD_SEC,
                "synth_count": _synth_count,
            })
        else:
            self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        global _last_used_ts, _synth_count
        if self.path.startswith("/warmup"):
            t0 = time.time()
            with _lock:
                _load_model()
                _last_used_ts = time.time()
            self._send_json(200, {"ok": True, "loaded": True, "elapsed": round(time.time() - t0, 2)})
            return
        if self.path.startswith("/unload"):
            with _lock:
                _unload_model_locked("api:/unload")
            self._send_json(200, {"ok": True, "unloaded": True})
            return
        if self.path.startswith("/shutdown"):
            with _lock:
                _unload_model_locked("api:/shutdown")
            self._send_json(200, {"ok": True, "shutting_down": True})
            if _server_ref is not None:
                threading.Thread(target=_server_ref.shutdown, daemon=True).start()
            return
        if not self.path.startswith("/tts"):
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            text = str(payload.get("text") or "").strip()
            if not text:
                self._send_json(400, {"ok": False, "error": "empty text"})
                return
            t0 = time.time()
            _last_used_ts = t0
            wav = _synth(
                text,
                str(payload.get("instruct") or ""),
                str(payload.get("prompt_wav") or ""),
                float(payload.get("speed") or 1.0),
                bool(payload.get("text_frontend", False)),
                str(payload.get("prompt_text") or ""),
                str(payload.get("style") or "natural"),
            )
            _last_used_ts = time.time()
            _synth_count += 1
            log.info("synth ok style=%s text=%r dur=%.1fs bytes=%d", payload.get("style", "natural"), text[:40], time.time() - t0, len(wav))
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav)))
            self.end_headers()
            self.wfile.write(wav)
        except Exception as exc:
            log.error("synth failed: %s\n%s", exc, traceback.format_exc())
            self._send_json(500, {"ok": False, "error": str(exc)})


def main():
    global _server_ref, _last_used_ts
    eager_load = os.environ.get("COSYVOICE_EAGER_LOAD", "0").strip() == "1"
    if eager_load:
        log.info("warming up CosyVoice3 eshili_e12 ...")
        try:
            _load_model()
            _last_used_ts = time.time()
        except Exception:
            log.error("warmup failed:\n%s", traceback.format_exc())
    else:
        log.info("CosyVoice3 server starting in lazy-VRAM mode (0 MB VRAM until first /tts, auto-unload after %ds idle)", IDLE_UNLOAD_SEC)
    threading.Thread(target=_idle_watchdog_loop, daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    _server_ref = srv
    log.info("listening on http://%s:%d", HOST, PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
