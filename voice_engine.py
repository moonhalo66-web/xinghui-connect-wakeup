# -*- coding: utf-8 -*-
"""星辉统一语音合成引擎 (GPT-SoVITS v2ProPlus + QQ 音频后处理 + 口语化文本清洗)"""

from __future__ import annotations

import xh_config as xc

import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.request

BASE_DIR = str(xc.ROOT)
VOICE_SLICES_DIR = os.path.join(BASE_DIR, "voice_slices")
CACHE_DIR = str(xc.DATA / "voice_cache")
FFMPEG_EXE = os.getenv("FFMPEG_EXE") or "ffmpeg"
if not os.path.exists(FFMPEG_EXE):
    FFMPEG_EXE = "ffmpeg"

SOVITS_URL = "http://127.0.0.1:9880/tts"
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# —— CosyVoice3 发声道（厄什栗 12 轮音色微调版，一句话控情绪）——
COSYVOICE_HOST = "127.0.0.1:9881"
COSYVOICE_TTS = f"http://{COSYVOICE_HOST}/tts"
COSYVOICE_HEALTH = f"http://{COSYVOICE_HOST}/health"
COSYVOICE_SERVER = os.path.join(BASE_DIR, "cosyvoice_server.py")
COSYVOICE_PY = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "cosyvoice3/.venv/Scripts/pythonw.exe")
if not os.path.exists(COSYVOICE_PY):
    COSYVOICE_PY = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "cosyvoice3/.venv/Scripts/python.exe")

# —— IndexTTS-2.5 顶配发声道（B站最新 2.5，五语 + 8维情感解耦 + BF16 极速）——
INDEXTTS_HOST = "127.0.0.1:9882"
INDEXTTS_TTS = f"http://{INDEXTTS_HOST}/tts"
INDEXTTS_HEALTH = f"http://{INDEXTTS_HOST}/health"
INDEXTTS_SERVER = os.path.join(BASE_DIR, "indextts_server.py")
INDEXTTS_PY = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "index-tts/.venv/Scripts/pythonw.exe")
if not os.path.exists(INDEXTTS_PY):
    INDEXTTS_PY = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "index-tts/.venv/Scripts/python.exe")
INDEXTTS_CFG = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "index-tts/checkpoints/config.yaml")

ENGINE_CFG = os.path.join(BASE_DIR, "data", "voice_engine.json")

# —— Irodori-TTS v5 日语 / 耳语 ASMR 扩展引擎 (speech.cpp v0.20+ Vulkan GPU) ——
SPEECH_CPP_EXE = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "speech-cpp/speech.exe")
IRODORI_MODEL = "irodori-tts-v5-pdd4"
IRODORI_DEVICE = "Vulkan1"
IRODORI_VOICE_GGUF = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "speech-cpp/voices/xinghui_sweet_jp.voice.gguf")
IRODORI_SPEAKER_KEYS = {"irodori", "ja", "jp", "japanese", "asmr", "whisper", "日语", "耳语"}

COSYVOICE_INSTRUCT = {
    "natural": "请用标准清晰的普通话，自然明朗、亲切活泼的少女语气说这句话",
    "playful": "请用标准清晰的普通话，活泼元气、有点得意又开心地说这句话",
    "gentle": "请用标准清晰的普通话，温柔轻声、带着关切和软萌的少女语气说这句话",
    "tsundere": "请用标准清晰的普通话，活泼元气、傲娇嘴硬又带点小得意地说这句话",
    "sad": "请用标准清晰的普通话，委屈难过、声音轻柔低落地说这句话",
    "shy": "请用标准清晰的普通话，害羞撒娇、小声软糯地说这句话",
    "surprised": "请用标准清晰的普通话，惊讶、眼睛发亮有点兴奋地说这句话",
    "lazy": "请用标准清晰的普通话，懒洋洋、放松随性地慢悠悠说这句话",
    "angry": "请用标准清晰的普通话，生气炸毛、理直气壮又带点傲娇地说这句话",
}


def _engine_mode() -> str:
    """读 data/voice_engine.json 决定说话走哪条通道：sovits(旧) / cosyvoice(重训版)。"""
    try:
        with open(ENGINE_CFG, "r", encoding="utf-8") as f:
            return str(json.load(f).get("engine") or "sovits").strip().lower()
    except Exception:
        return "sovits"


def _cosyvoice_alive(timeout: float = 1.5) -> bool:
    try:
        with _DIRECT_OPENER.open(COSYVOICE_HEALTH, timeout=timeout) as resp:
            return bool(json.loads(resp.read().decode("utf-8")).get("ok"))
    except Exception:
        return False


def _cosyvoice_ensure(timeout: float = 120.0) -> bool:
    """服务不在就通过 WMI 独立进程拉起来并等模型加载完；冷启动大约 25~45s。"""
    if _cosyvoice_alive():
        return True
    if not (os.path.exists(COSYVOICE_PY) and os.path.exists(COSYVOICE_SERVER)):
        return False
    try:
        logs_dir = os.path.join(BASE_DIR, "logs")
        os.makedirs(logs_dir, exist_ok=True)
        flags = 0x08000000 if os.name == "nt" else 0
        if os.name == "nt":
            ps = (
                "$si = ([wmiclass]'Win32_ProcessStartup').CreateInstance(); $si.ShowWindow = 0; "
                f"$cmd = '\"{COSYVOICE_PY}\" -u \"{COSYVOICE_SERVER}\"'; "
                f"([wmiclass]'Win32_Process').Create($cmd, '{BASE_DIR}', $si) | Out-Null"
            )
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=flags, check=False)
        else:
            logf = open(os.path.join(logs_dir, "cosyvoice_server.log"), "a", encoding="utf-8", errors="replace")
            subprocess.Popen([COSYVOICE_PY, "-u", COSYVOICE_SERVER], cwd=BASE_DIR, stdout=logf, stderr=subprocess.STDOUT)
    except Exception as err:
        print(f"[voice_engine] CosyVoice 服务启动失败: {err}")
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(2)
        if _cosyvoice_alive():
            return True
    print("[voice_engine] CosyVoice 服务等待超时")
    return False


def _build_dynamic_cosy_instruct(eff_style: str, clean_text: str) -> str:
    """结合星辉实时生命节律（心情/不安/时段/暗涌）动态微调 CosyVoice3 情感指令，让语气更有活人层次感。"""
    base = COSYVOICE_INSTRUCT.get(eff_style, COSYVOICE_INSTRUCT["natural"])
    nuances: list[str] = []
    try:
        hour = time.localtime().tm_hour
        if hour >= 23 or hour < 7:
            nuances.append("夜深了声音稍微轻柔贴耳一点")
        import life_rhythm
        st = life_rhythm._load_raw_state()
        mood = float(st.get("mood", 75.0))
        anx = float(st.get("anxiety", 15.0))
        if eff_style in ("natural", "playful") and mood >= 84:
            nuances.append("带着藏不住的轻快笑意")
        elif eff_style == "natural" and mood <= 52:
            nuances.append("略微带一点慵懒松弛感")
        elif eff_style in ("gentle", "shy") and anx >= 45:
            nuances.append("语气里带一点小心翼翼的在意")
    except Exception:
        pass
    if nuances:
        return f"{base}，{'，'.join(nuances[:2])}"
    return base


def _qa_check_wav(wav_path: str, clean_text: str) -> tuple[bool, float, str]:
    """
    轻量声学质检门控（纯标准库 wave + numpy，<30ms）：
    检测异常过长复读、极短截断、死静音、严重削波爆音与尾部突兀切断。
    返回 (passed, score_0_to_100, reason)。
    """
    try:
        import wave
        import numpy as np

        if not os.path.exists(wav_path) or os.path.getsize(wav_path) < 2000:
            return False, 0.0, "file_too_small"
        with wave.open(wav_path, "rb") as wf:
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            raw = wf.readframes(n_frames)
        if sr <= 0 or n_frames <= 0 or sw != 2:
            return True, 75.0, "non_pcm16_skip"
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            arr = arr.reshape(-1, ch).mean(axis=1)
        dur = len(arr) / float(sr)

        # 估算等效字重
        cjk = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff]", clean_text or ""))
        en_w = len(re.findall(r"[A-Za-z]+", clean_text or ""))
        nums = len(re.findall(r"\d+", clean_text or ""))
        weight = max(1.0, cjk + en_w * 2.0 + nums * 1.5)

        min_dur = max(0.35, weight * 0.08)
        max_dur = max(9.5, weight * 0.58 + 5.0)
        peak = float(np.max(np.abs(arr))) if len(arr) else 0.0
        clip_ratio = float(np.mean(np.abs(arr) >= 0.985)) if len(arr) else 0.0

        # 能量分帧评估静音比与尾音截断
        win = max(1, int(sr * 0.02))
        n_win = len(arr) // win
        rms = np.sqrt(np.mean(arr[: n_win * win].reshape(n_win, win) ** 2, axis=1)) if n_win > 0 else np.array([0.0])
        sil_ratio = float(np.mean(rms < 0.008)) if len(rms) else 1.0
        tail_rms = float(np.mean(rms[-2:])) if len(rms) >= 2 else 0.0
        med_rms = float(np.median(rms[rms > 0.01])) if np.any(rms > 0.01) else 0.05

        issues: list[str] = []
        score = 100.0
        if peak < 0.015:
            issues.append(f"near_silent(peak={peak:.3f})")
            score -= 60
        if dur < min_dur:
            issues.append(f"too_short({dur:.2f}s<{min_dur:.2f}s)")
            score -= 45
        if dur > max_dur:
            issues.append(f"too_long_loop({dur:.1f}s>{max_dur:.1f}s)")
            score -= 50
        if clip_ratio > 0.02:
            issues.append(f"clipping({clip_ratio:.3f})")
            score -= 35
        if sil_ratio > 0.72 and dur > 2.5:
            issues.append(f"excessive_silence({sil_ratio:.2f})")
            score -= 30
        if tail_rms > med_rms * 0.85 and tail_rms > 0.06:
            issues.append(f"tail_cutoff(tail={tail_rms:.3f})")
            score -= 25

        passed = score >= 65.0
        return passed, round(max(0.0, score), 1), (",".join(issues) if issues else "ok")
    except Exception as exc:
        return True, 80.0, f"qa_skip:{exc}"


def _indextts_alive(timeout: float = 1.5) -> bool:
    try:
        with _DIRECT_OPENER.open(INDEXTTS_HEALTH, timeout=timeout) as resp:
            d = json.loads(resp.read().decode("utf-8"))
            return bool(d.get("ok") and d.get("model_ready", True))
    except Exception:
        return False


def _indextts_ensure(timeout: float = 90.0) -> bool:
    if _indextts_alive():
        return True
    if not (os.path.exists(INDEXTTS_PY) and os.path.exists(INDEXTTS_SERVER) and os.path.exists(INDEXTTS_CFG)):
        return False
    # Do not stop another application's voice or GPU service.
    try:
        import proc_utils
        ok, _ = proc_utils.spawn_wmi_detached(f'"{INDEXTTS_PY}" -u "{INDEXTTS_SERVER}"', BASE_DIR)
        if not ok:
            proc_utils.spawn_silent([INDEXTTS_PY, "-u", INDEXTTS_SERVER], log_path=os.path.join(BASE_DIR, "data", "indextts_server.log"), strip_proxy=True, cwd=BASE_DIR)
    except Exception as err:
        print(f"[voice_engine] IndexTTS-2.5 服务启动失败: {err}")
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1.5)
        if _indextts_alive():
            return True
    print("[voice_engine] IndexTTS-2.5 服务等待超时")
    return False


def _synthesize_indextts(clean_text: str, style: str | None, speed: float, out_mp3: str) -> str | None:
    eff_style = _resolve_style_name(style) or _pick_auto_style(clean_text) or "natural"
    if not _indextts_ensure():
        return None
    best_wav: str | None = None
    best_score = -1.0
    temps: list[str] = []
    try:
        for attempt in range(2):
            cur_style = eff_style if attempt == 0 else "natural"
            payload = {
                "text": clean_text,
                "style": cur_style,
                "speed": round(max(0.8, min(1.3, speed)), 2),
                "emo_alpha": 0.70 if attempt == 0 else 0.45,
            }
            req = urllib.request.Request(
                INDEXTTS_TTS,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            temp_wav = os.path.join(CACHE_DIR, f"idx25_{int(time.time() * 1000)}_{attempt}.wav")
            temps.append(temp_wav)
            with _DIRECT_OPENER.open(req, timeout=240) as resp:
                with open(temp_wav, "wb") as wf:
                    wf.write(resp.read())
            passed, score, reason = _qa_check_wav(temp_wav, clean_text)
            if score > best_score:
                best_score = score
                best_wav = temp_wav
            if passed:
                break
            print(f"[voice_qa/IndexTTS-2.5] 第 {attempt + 1} 次触发质检 ({reason}, score={score})，自动重试...")
        if best_wav and _convert_wav_to_qq_mp3_clean(best_wav, out_mp3):
            return out_mp3
    finally:
        for tw in temps:
            if os.path.exists(tw):
                try:
                    os.remove(tw)
                except Exception:
                    pass
    return None


def _synthesize_cosyvoice(clean_text: str, style: str | None, speed: float, out_mp3: str) -> str | None:
    eff_style = _resolve_style_name(style) or _pick_auto_style(clean_text) or "natural"
    instruct = _build_dynamic_cosy_instruct(eff_style, clean_text)
    if not _cosyvoice_ensure():
        return None

    best_wav: str | None = None
    best_score = -1.0
    temps: list[str] = []
    try:
        for attempt in range(2):
            cur_style = eff_style if attempt == 0 else ("natural" if eff_style != "natural" else eff_style)
            cur_instruct = instruct if attempt == 0 else COSYVOICE_INSTRUCT.get(cur_style, COSYVOICE_INSTRUCT["natural"])
            payload = {
                "text": clean_text,
                "style": cur_style,
                "instruct": cur_instruct,
                "speed": round(max(0.8, min(1.3, speed)), 2),
            }
            req = urllib.request.Request(
                COSYVOICE_TTS,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            temp_wav = os.path.join(CACHE_DIR, f"cosy_{int(time.time() * 1000)}_{attempt}.wav")
            temps.append(temp_wav)
            with _DIRECT_OPENER.open(req, timeout=240) as resp:
                with open(temp_wav, "wb") as wf:
                    wf.write(resp.read())
            passed, score, reason = _qa_check_wav(temp_wav, clean_text)
            if score > best_score:
                best_score = score
                best_wav = temp_wav
            if passed:
                if attempt > 0:
                    print(f"[voice_qa] 重录第 {attempt + 1} 次质检通过 (score={score})")
                break
            print(f"[voice_qa] 第 {attempt + 1} 次合成触发质检告警 ({reason}, score={score})，自动重试一次...")

        if best_wav and _convert_wav_to_qq_mp3_clean(best_wav, out_mp3):
            return out_mp3
    finally:
        for tw in temps:
            if os.path.exists(tw):
                try:
                    os.remove(tw)
                except Exception:
                    pass
    return None

# 经过人工试听与无气口筛选的高表现力参考音频预设 (4.2~8.0s 黄金区间，32kHz 单声道去噪纯净 WAV)
VOICE_PRESETS = {
    "natural": {
        "style_key": "natural",
        "ref_audio": os.path.join(VOICE_SLICES_DIR, "herta_lively_clean.wav"),
        "fallback_mp3": os.path.join(VOICE_SLICES_DIR, "herta_01.mp3"),
        "aux_refs": [
            os.path.join(VOICE_SLICES_DIR, "herta_happy_clean.wav"),
            os.path.join(VOICE_SLICES_DIR, "herta_shy_clean.wav"),
        ],
        "prompt_text": "好看吗？跟我小时候比，勉强也就七分相似吧。",
        "prompt_lang": "zh",
        "top_k": 15,
        "top_p": 0.94,
        "temperature": 0.86,
        "repetition_penalty": 1.25,
        "speed_mul": 1.02,
    },
    "playful": {
        "style_key": "playful",
        "ref_audio": os.path.join(VOICE_SLICES_DIR, "herta_happy_clean.wav"),
        "fallback_mp3": os.path.join(VOICE_SLICES_DIR, "herta_02.mp3"),
        "aux_refs": [
            os.path.join(VOICE_SLICES_DIR, "herta_lively_clean.wav"),
            os.path.join(VOICE_SLICES_DIR, "herta_calm_clean.wav"),
        ],
        "prompt_text": "已经让公司的家伙把账号全部冻结了，估计那小姑娘现在正抱着电脑痛哭流涕吧。",
        "prompt_lang": "zh",
        "top_k": 14,
        "top_p": 0.92,
        "temperature": 0.84,
        "repetition_penalty": 1.30,
        "speed_mul": 1.02,
    },
    "gentle": {
        "style_key": "gentle",
        "ref_audio": os.path.join(VOICE_SLICES_DIR, "herta_calm_clean.wav"),
        "fallback_mp3": os.path.join(VOICE_SLICES_DIR, "herta_01.mp3"),
        "aux_refs": [
            os.path.join(VOICE_SLICES_DIR, "herta_lively_clean.wav"),
            os.path.join(VOICE_SLICES_DIR, "herta_happy_clean.wav"),
        ],
        "prompt_text": "第三面镜，你来负责生成数据精神体吧。",
        "prompt_lang": "zh",
        "top_k": 12,
        "top_p": 0.90,
        "temperature": 0.78,
        "repetition_penalty": 1.30,
        "speed_mul": 0.96,
    },
    "tsundere": {
        "style_key": "tsundere",
        "ref_audio": os.path.join(VOICE_SLICES_DIR, "herta_lively_clean.wav"),
        "fallback_mp3": os.path.join(VOICE_SLICES_DIR, "herta_02.mp3"),
        "aux_refs": [
            os.path.join(VOICE_SLICES_DIR, "herta_happy_clean.wav"),
            os.path.join(VOICE_SLICES_DIR, "herta_shy_clean.wav"),
        ],
        "prompt_text": "好看吗？跟我小时候比，勉强也就七分相似吧。",
        "prompt_lang": "zh",
        "top_k": 15,
        "top_p": 0.94,
        "temperature": 0.86,
        "repetition_penalty": 1.25,
        "speed_mul": 1.02,
    },
    "sad": {
        "style_key": "sad",
        "ref_audio": os.path.join(VOICE_SLICES_DIR, "herta_sad_clean.wav"),
        "fallback_mp3": os.path.join(VOICE_SLICES_DIR, "herta_01.mp3"),
        "aux_refs": [
            os.path.join(VOICE_SLICES_DIR, "herta_calm_clean.wav"),
            os.path.join(VOICE_SLICES_DIR, "herta_lively_clean.wav"),
        ],
        "prompt_text": "当然，往深了说，没那么简单。这个项目现在也遇到了很多问题，并不顺利。",
        "prompt_lang": "zh",
        "top_k": 12,
        "top_p": 0.90,
        "temperature": 0.78,
        "repetition_penalty": 1.30,
        "speed_mul": 0.94,
    },
    "shy": {
        "style_key": "shy",
        "ref_audio": os.path.join(VOICE_SLICES_DIR, "herta_shy_clean.wav"),
        "fallback_mp3": os.path.join(VOICE_SLICES_DIR, "herta_01.mp3"),
        "aux_refs": [
            os.path.join(VOICE_SLICES_DIR, "herta_lively_clean.wav"),
            os.path.join(VOICE_SLICES_DIR, "herta_calm_clean.wav"),
        ],
        "prompt_text": "当然能呀，我还等着你呢，噢，你说的回是，噢，倒也不是不行。",
        "prompt_lang": "zh",
        "top_k": 14,
        "top_p": 0.93,
        "temperature": 0.84,
        "repetition_penalty": 1.30,
        "speed_mul": 0.98,
    },
    "surprised": {
        "style_key": "surprised",
        "ref_audio": os.path.join(VOICE_SLICES_DIR, "herta_surprised_clean.wav"),
        "fallback_mp3": os.path.join(VOICE_SLICES_DIR, "herta_02.mp3"),
        "aux_refs": [
            os.path.join(VOICE_SLICES_DIR, "herta_lively_clean.wav"),
            os.path.join(VOICE_SLICES_DIR, "herta_happy_clean.wav"),
        ],
        "prompt_text": "啊，我输啦，这枚资格徽章就交给你们吧。",
        "prompt_lang": "zh",
        "top_k": 15,
        "top_p": 0.94,
        "temperature": 0.88,
        "repetition_penalty": 1.28,
        "speed_mul": 1.04,
    },
    "lazy": {
        "style_key": "lazy",
        "ref_audio": os.path.join(VOICE_SLICES_DIR, "herta_lazy_clean.wav"),
        "fallback_mp3": os.path.join(VOICE_SLICES_DIR, "herta_03.mp3"),
        "aux_refs": [
            os.path.join(VOICE_SLICES_DIR, "herta_calm_clean.wav"),
            os.path.join(VOICE_SLICES_DIR, "herta_lively_clean.wav"),
        ],
        "prompt_text": "你真的很怪哎。这个地方有什么好的？我都不怎么乐意待在这儿。",
        "prompt_lang": "zh",
        "top_k": 12,
        "top_p": 0.90,
        "temperature": 0.80,
        "repetition_penalty": 1.30,
        "speed_mul": 0.94,
    },
    "angry": {
        "style_key": "angry",
        "ref_audio": os.path.join(VOICE_SLICES_DIR, "herta_angry_clean.wav"),
        "fallback_mp3": os.path.join(VOICE_SLICES_DIR, "herta_03.mp3"),
        "aux_refs": [
            os.path.join(VOICE_SLICES_DIR, "herta_lively_clean.wav"),
            os.path.join(VOICE_SLICES_DIR, "herta_tsun_clean.wav"),
        ],
        "prompt_text": "我再说最后一遍，我不关心阮梅又跟你吹了什么耳旁风，想关停模拟宇宙？门都没有！",
        "prompt_lang": "zh",
        "top_k": 14,
        "top_p": 0.92,
        "temperature": 0.86,
        "repetition_penalty": 1.30,
        "speed_mul": 1.03,
    },
}

# —— 重训声线：三月七参考音（SoVITS 通道，字正腔圆版）——
# 参考音和转写都来自剪辑好的三月七干声，四条辅参考按音高贴原声挑选。
_M7_ROOT = str(xc.ROOT / "voice_slices")
_M7_REF = os.path.join(_M7_ROOT, "m7_ref2", "m7_main.wav")
_M7_AUX = [
    os.path.join(_M7_ROOT, "seg_cache", name)
    for name in ("seg_016.wav", "seg_001.wav", "seg_032.wav", "seg_004.wav")
]
_M7_PROMPT = "听说杨叔曾经是秘密组织的首领，拯救过星球，当过老师，还画过动画的原画。"
if os.path.exists(_M7_REF):
    for _cfg in VOICE_PRESETS.values():
        _cfg["ref_audio"] = _M7_REF
        _cfg["aux_refs"] = [p for p in _M7_AUX if os.path.exists(p)]
        _cfg["prompt_text"] = _M7_PROMPT
        _cfg["top_k"] = 12
        _cfg["top_p"] = 0.88
        _cfg["temperature"] = 0.78
        _cfg["repetition_penalty"] = 1.32
        _cfg["speed_mul"] = 1.02

# —— 扩展声线：崩坏：星穹铁道 · 花火 (Sparkle / Hanabi) 双模型满血 v2ProPlus ——
_HANABI_DIR = os.path.join(VOICE_SLICES_DIR, "hanabi")
_HANABI_NATURAL = os.path.join(_HANABI_DIR, "hanabi_hq_natural.wav")
_HANABI_PLAYFUL = os.path.join(_HANABI_DIR, "hanabi_hq_playful.wav")
_HANABI_ASK = os.path.join(_HANABI_DIR, "hanabi_hq_ask.wav")
_HANABI_GENTLE = os.path.join(_HANABI_DIR, "hanabi_hq_gentle.wav")
_HANABI_TSUNDERE = os.path.join(_HANABI_DIR, "hanabi_hq_tsundere.wav")
_HANABI_SHY = os.path.join(_HANABI_DIR, "hanabi_hq_shy.wav")
_HANABI_SURPRISED = os.path.join(_HANABI_DIR, "hanabi_hq_surprised.wav")
_HANABI_ANGRY = os.path.join(_HANABI_DIR, "hanabi_hq_angry.wav")
_HANABI_SAD = os.path.join(_HANABI_DIR, "hanabi_hq_sad.wav")
_HANABI_MAIN = _HANABI_NATURAL if os.path.exists(_HANABI_NATURAL) else os.path.join(_HANABI_DIR, "hanabi_main.wav")
_HANABI_AUX_CORE = [
    p for p in (_HANABI_NATURAL, _HANABI_PLAYFUL, _HANABI_ASK, _HANABI_GENTLE) if os.path.exists(p)
]

HANABI_PRESETS = {
    "natural": {
        "style_key": "natural",
        "ref_audio": _HANABI_GENTLE,
        "fallback_mp3": _HANABI_MAIN,
        "aux_refs": _HANABI_AUX_CORE,
        "prompt_text": "秘密，还好我跑得快，要是再晚一点，你就看不到我准备的烟花了。",
        "prompt_lang": "zh",
        "top_k": 12,
        "top_p": 0.85,
        "temperature": 0.72,
        "repetition_penalty": 1.32,
        "speed_mul": 1.0,
    },
    "playful": {
        "style_key": "playful",
        "ref_audio": _HANABI_PLAYFUL,
        "fallback_mp3": _HANABI_MAIN,
        "aux_refs": _HANABI_AUX_CORE,
        "prompt_text": "乐子人调查乐子事件，我敢打包票，绝对不会出现事故的！",
        "prompt_lang": "zh",
        "top_k": 14,
        "top_p": 0.88,
        "temperature": 0.76,
        "repetition_penalty": 1.32,
        "speed_mul": 1.0,
    },
    "gentle": {
        "style_key": "gentle",
        "ref_audio": _HANABI_GENTLE,
        "fallback_mp3": _HANABI_MAIN,
        "aux_refs": _HANABI_AUX_CORE,
        "prompt_text": "秘密，还好我跑得快，要是再晚一点，你就看不到我准备的烟花了。",
        "prompt_lang": "zh",
        "top_k": 12,
        "top_p": 0.85,
        "temperature": 0.72,
        "repetition_penalty": 1.32,
        "speed_mul": 1.0,
    },
    "tsundere": {
        "style_key": "tsundere",
        "ref_audio": _HANABI_TSUNDERE,
        "fallback_mp3": _HANABI_MAIN,
        "aux_refs": _HANABI_AUX_CORE,
        "prompt_text": "当我没读过匹诺康尼历史么？别想把我卷进你们无聊的办公室政治。",
        "prompt_lang": "zh",
        "top_k": 14,
        "top_p": 0.88,
        "temperature": 0.76,
        "repetition_penalty": 1.32,
        "speed_mul": 1.0,
    },
    "sad": {
        "style_key": "sad",
        "ref_audio": _HANABI_SAD,
        "fallback_mp3": _HANABI_MAIN,
        "aux_refs": _HANABI_AUX_CORE,
        "prompt_text": "活在梦里的人们，真的能够远离痛苦，收获真正的幸福吗？",
        "prompt_lang": "zh",
        "top_k": 12,
        "top_p": 0.85,
        "temperature": 0.70,
        "repetition_penalty": 1.32,
        "speed_mul": 1.0,
    },
    "shy": {
        "style_key": "shy",
        "ref_audio": _HANABI_SHY,
        "fallback_mp3": _HANABI_MAIN,
        "aux_refs": _HANABI_AUX_CORE,
        "prompt_text": "你可千万，别让我失望哦？",
        "prompt_lang": "zh",
        "top_k": 12,
        "top_p": 0.85,
        "temperature": 0.72,
        "repetition_penalty": 1.32,
        "speed_mul": 1.0,
    },
    "surprised": {
        "style_key": "surprised",
        "ref_audio": _HANABI_SURPRISED,
        "fallback_mp3": _HANABI_MAIN,
        "aux_refs": _HANABI_AUX_CORE,
        "prompt_text": "何止！有一次我戴着哀嚎面具，混进了他们的剧团。",
        "prompt_lang": "zh",
        "top_k": 14,
        "top_p": 0.88,
        "temperature": 0.78,
        "repetition_penalty": 1.32,
        "speed_mul": 1.0,
    },
    "lazy": {
        "style_key": "lazy",
        "ref_audio": _HANABI_ASK,
        "fallback_mp3": _HANABI_MAIN,
        "aux_refs": _HANABI_AUX_CORE,
        "prompt_text": "你听起来很有把握嘛，显得你已经把家族那位鸡翅膀男孩搞定了似的。",
        "prompt_lang": "zh",
        "top_k": 12,
        "top_p": 0.85,
        "temperature": 0.72,
        "repetition_penalty": 1.32,
        "speed_mul": 1.0,
    },
    "angry": {
        "style_key": "angry",
        "ref_audio": _HANABI_ANGRY,
        "fallback_mp3": _HANABI_MAIN,
        "aux_refs": _HANABI_AUX_CORE,
        "prompt_text": "秩序、社会规范、人类虚构的道德准绳，我都已经这么努力了，它们还是不肯放过我！",
        "prompt_lang": "zh",
        "top_k": 14,
        "top_p": 0.88,
        "temperature": 0.76,
        "repetition_penalty": 1.32,
        "speed_mul": 1.0,
    },
}

# —— 扩展声线：自定义扩展声线示例 (v2ProPlus) ——
_CUSTOM_VOICE_DIR = os.path.join(VOICE_SLICES_DIR, "custom_voice")
_CUSTOM_VOICE_MAIN = os.path.join(_CUSTOM_VOICE_DIR, "custom_voice_0485.wav")
_CUSTOM_VOICE_PROMPT = "香气也很柔软，光是闻起来，却让人感觉很幸福"

def _make_custom_voice_preset(style_key: str, top_k: int = 15, top_p: float = 0.95, temperature: float = 0.92, speed_mul: float = 1.0) -> dict:
    return {
        "style_key": style_key,
        "ref_audio": _CUSTOM_VOICE_MAIN,
        "fallback_mp3": _CUSTOM_VOICE_MAIN,
        "aux_refs": [],
        "prompt_text": _CUSTOM_VOICE_PROMPT,
        "prompt_lang": "zh",
        "top_k": top_k,
        "top_p": top_p,
        "temperature": temperature,
        "repetition_penalty": 1.35,
        "speed_mul": speed_mul,
    }

CUSTOM_VOICE_PRESETS = {
    "natural": _make_custom_voice_preset("natural", top_k=15, top_p=0.95, temperature=0.90, speed_mul=1.0),
    "playful": _make_custom_voice_preset("playful", top_k=16, top_p=0.98, temperature=0.98, speed_mul=1.03),
    "gentle": _make_custom_voice_preset("gentle", top_k=12, top_p=0.90, temperature=0.82, speed_mul=0.96),
    "tsundere": _make_custom_voice_preset("tsundere", top_k=15, top_p=0.95, temperature=0.95, speed_mul=1.02),
    "sad": _make_custom_voice_preset("sad", top_k=12, top_p=0.88, temperature=0.80, speed_mul=0.94),
    "shy": _make_custom_voice_preset("shy", top_k=13, top_p=0.92, temperature=0.88, speed_mul=0.97),
    "surprised": _make_custom_voice_preset("surprised", top_k=16, top_p=0.98, temperature=1.00, speed_mul=1.04),
    "lazy": _make_custom_voice_preset("lazy", top_k=12, top_p=0.88, temperature=0.82, speed_mul=0.95),
    "angry": _make_custom_voice_preset("angry", top_k=15, top_p=0.95, temperature=0.96, speed_mul=1.03),
}

SPEAKER_PRESETS = {
    "march7": VOICE_PRESETS,
    "hanabi": HANABI_PRESETS,
    "custom_voice": CUSTOM_VOICE_PRESETS,
}

# 各声线对应的 GPT + SoVITS 双权重（自动热切换，互相完全隔离不串音）
SPEAKER_WEIGHTS = {
    "march7": {
        "gpt": "GPT_SoVITS/pretrained_models/s1v3.ckpt",
        "sovits": "SoVITS_weights_v2ProPlus/m7b_e8.pth",
    },
    "hanabi": {
        "gpt": "GPT_SoVITS/pretrained_models/s1v3.ckpt",
        "sovits": "SoVITS_weights_v2ProPlus/hanabi_hq_e12_s684.pth",
    },
    "custom_voice": {
        "gpt": "GPT_weights_v2ProPlus/custom_voice-e15.ckpt",
        "sovits": "SoVITS_weights_v2ProPlus/custom_voice_e10_s1040.pth",
    },
}
_CURRENT_WEIGHTS: tuple[str, str] | None = None


def _ensure_sovits_weights(speaker: str | None = None) -> None:
    """按声线自动热切换 GPT-SoVITS 后端的 GPT + SoVITS 双权重。"""
    global _CURRENT_WEIGHTS
    eff = _resolve_speaker(speaker)
    cfg = SPEAKER_WEIGHTS.get(eff, SPEAKER_WEIGHTS["march7"])
    pair = (cfg["gpt"], cfg["sovits"])
    if _CURRENT_WEIGHTS == pair:
        return
    try:
        import urllib.parse
        u_gpt = f"http://127.0.0.1:9880/set_gpt_weights?weights_path={urllib.parse.quote(cfg['gpt'])}"
        u_sov = f"http://127.0.0.1:9880/set_sovits_weights?weights_path={urllib.parse.quote(cfg['sovits'])}"
        with _DIRECT_OPENER.open(u_gpt, timeout=30) as r1:
            ok1 = (r1.status == 200)
        with _DIRECT_OPENER.open(u_sov, timeout=30) as r2:
            ok2 = (r2.status == 200)
        if ok1 and ok2:
            _CURRENT_WEIGHTS = pair
            print(f"[voice_engine] 已切换双权重 ({eff}) -> GPT={cfg['gpt']} | SoVITS={cfg['sovits']}")
    except Exception as err:
        print(f"[voice_engine] 切换双权重失败 ({eff}): {err}")

_SPEAKER_ALIASES = {
    "eshili": "eshili",
    "厄什栗": "eshili",
    "星辉": "eshili",
    "默认": "eshili",
    "default": "eshili",
    "march7": "march7",
    "m7": "march7",
    "三月七": "march7",
    "custom_voice": "custom_voice",
    "custom": "custom_voice",
    "自定义声线": "custom_voice",
    "hanabi": "hanabi",
    "sparkle": "hanabi",
    "花火": "hanabi",
    "崩铁花火": "hanabi",
}


def _resolve_speaker(speaker: str | None = None) -> str:
    """解析声线名（支持中英文别名），未指定时从 data/voice_engine.json 读取默认 speaker。"""
    raw = (speaker or "").strip()
    if not raw:
        try:
            with open(ENGINE_CFG, "r", encoding="utf-8") as f:
                raw = str(json.load(f).get("speaker") or "march7").strip()
        except Exception:
            raw = "march7"
    norm = raw.lower()
    resolved = _SPEAKER_ALIASES.get(raw) or _SPEAKER_ALIASES.get(norm) or "march7"
    if resolved == "custom_voice" and not os.path.exists(_CUSTOM_VOICE_MAIN):
        resolved = "hanabi"
    if resolved == "hanabi" and not os.path.exists(_HANABI_MAIN):
        return "march7"
    return resolved


def _get_presets_table(speaker: str | None = None) -> dict:
    return SPEAKER_PRESETS.get(_resolve_speaker(speaker), VOICE_PRESETS)

_STYLE_ALIASES = {
    "自然": "natural",
    "开心": "playful",
    "得意": "playful",
    "欢快": "playful",
    "温柔": "gentle",
    "平静": "gentle",
    "安抚": "gentle",
    "傲娇": "tsundere",
    "委屈": "sad",
    "伤心": "sad",
    "难过": "sad",
    "低落": "sad",
    "撒娇": "shy",
    "害羞": "shy",
    "软萌": "shy",
    "coquettish": "shy",
    "惊讶": "surprised",
    "惊喜": "surprised",
    "好奇": "surprised",
    "慵懒": "lazy",
    "无聊": "lazy",
    "敷衍": "lazy",
    "困": "lazy",
    "生气": "angry",
    "愤怒": "angry",
    "训斥": "angry",
}

_ANGRY_HINTS = ("再说最后一遍", "真的要生气", "要生气了", "生气了", "气死", "气炸", "可恶", "过分", "别惹", "不许再", "滚开", "找打", "讨厌死")
_SAD_HINTS = ("委屈", "呜呜", "想哭", "难过", "伤心", "失落", "失望", "沮丧", "心碎", "哭了", "搞砸", "好惨", "好痛", "好烦啊", "太差了")
_SHY_HINTS = ("好不好嘛", "人家", "摸摸头", "抱紧", "撒娇", "脸红", "害羞", "想你", "陪我嘛", "最喜欢", "超喜欢", "最爱你", "贴贴", "亲亲", "乖啦")
_SURPRISED_HINTS = ("天哪", "居然", "竟然", "哇塞", "太夸张", "真的假的", "不会吧", "怎么回事", "什么鬼", "大吃一惊", "惊讶", "惊呆", "咦")
_LAZY_HINTS = ("好无聊", "无聊死", "好困", "困死", "懒得", "不想动", "摸鱼", "躺平", "摆烂", "打瞌睡", "发呆", "好懒", "明天再说", "歇会儿")
_TSUNDERE_HINTS = ("笨蛋", "哼", "才不是", "才没有", "无可奉告", "死鬼", "懒得理", "嫌弃", "少管", "闭嘴", "傻瓜", "憨憨")
_GENTLE_HINTS = ("辛苦", "休息", "累坏", "早点睡", "熬夜", "抱抱", "别硬撑", "没关系", "别怕", "晚安", "安慰")
_PLAYFUL_HINTS = ("哈哈", "嘻嘻", "嘿嘿", "好耶", "搞定", "起飞", "夸我", "太棒", "大获全胜", "厉害吧")

_EMOTION_ROUTING = (
    ("angry", _ANGRY_HINTS),
    ("sad", _SAD_HINTS),
    ("shy", _SHY_HINTS),
    ("surprised", _SURPRISED_HINTS),
    ("lazy", _LAZY_HINTS),
    ("tsundere", _TSUNDERE_HINTS),
    ("gentle", _GENTLE_HINTS),
    ("playful", _PLAYFUL_HINTS),
)

_UNITS_MAP = {
    "GB": " G",
    "MB": "兆",
    "KB": " K",
    "TB": " T",
    "GHZ": " G 赫兹",
    "MHZ": "兆赫兹",
    "KHZ": "千赫兹",
    "HZ": "赫兹",
    "MS": "毫秒",
    "FPS": "帧",
}

_ACRONYM_MAP = {
    "API": "A P 爱",
    "UI": "U 爱",
    "AI": "A 爱",
    "QQ": "Q Q",
    "GPU": "G P U",
    "CPU": "C P U",
    "IDE": "I D E",
    "SDK": "S D K",
    "PDF": "P D F",
    "URL": "U R L",
    "TTS": "T T S",
    "IOS": "爱OS",
    "VIP": "V I P",
    "PPT": "P P T",
    "PNG": "P N G",
    "JPG": "J P G",
    "MP3": "M P 三",
    "MP4": "M P 四",
    "PC": "P C",
    "OK": "O K",
    "VR": "V R",
    "LLM": "L L M",
}


def _int_to_cn(num_str: str) -> str:
    """将常见 0~99999 的整数转为自然汉语口语读法，避免模型逐位硬读零零。"""
    if not num_str.isdigit() or len(num_str) > 5 or (len(num_str) > 1 and num_str.startswith("0")):
        return num_str
    n = int(num_str)
    if n == 0:
        return "零"
    digits = "零一二三四五六七八九"
    units = ["", "十", "百", "千", "万"]
    s = str(n)
    length = len(s)
    parts = []
    zero_pending = False
    for idx, ch in enumerate(s):
        d = int(ch)
        pos = length - 1 - idx
        if d == 0:
            zero_pending = True
        else:
            if zero_pending:
                parts.append("零")
                zero_pending = False
            if not (d == 1 and pos == 1 and length == 2):
                parts.append(digits[d])
            parts.append(units[pos])
    return "".join(parts)


def _decimal_to_cn(num_str: str) -> str:
    """将整数或小数转为自然汉语读法，例如 2.1 -> 二点一，500 -> 五百。"""
    if "." in num_str:
        head, tail = num_str.split(".", 1)
        digits = {"0": "零", "1": "一", "2": "二", "3": "三", "4": "四", "5": "五", "6": "六", "7": "七", "8": "八", "9": "九"}
        tail_cn = "".join(digits.get(c, c) for c in tail)
        return f"{_int_to_cn(head)}点{tail_cn}"
    return _int_to_cn(num_str)


def _pick_auto_style(text: str) -> str:
    """根据文本语气词与关键词自动匹配最贴合的 9 维日常情绪音色。"""
    for style_key, hints in _EMOTION_ROUTING:
        if any(k in text for k in hints):
            return style_key
    return "natural"


def _resolve_style_name(style: str | None) -> str | None:
    """规范化并解析显式传入的情绪名称或中英文别名。"""
    if not style:
        return None
    norm = style.strip().lower()
    if norm in VOICE_PRESETS:
        return norm
    return _STYLE_ALIASES.get(style.strip()) or _STYLE_ALIASES.get(norm)


def _refine_preset(clean_text: str, preset: dict, explicit_style: str | None = None, speaker: str | None = None) -> dict:
    """补充完整预设配置（含 aux_refs、采样参数与语速微调），未指定风格时自动细致路由情绪。"""
    table = _get_presets_table(speaker)
    resolved = _resolve_style_name(explicit_style)
    key = resolved or preset.get("name")
    if not resolved and (not key or key == "natural"):
        key = _pick_auto_style(clean_text)

    matched_cfg = table.get(key) or next(
        (cfg for cfg in table.values() if cfg["prompt_text"] == preset.get("prompt_text")),
        table["natural"],
    )
    merged = dict(matched_cfg)
    merged["name"] = matched_cfg["style_key"]
    merged["ref_audio_path"] = (
        preset.get("ref_audio_path")
        if preset.get("name") == matched_cfg["style_key"] and preset.get("ref_audio_path")
        else (matched_cfg["ref_audio"] if os.path.exists(matched_cfg["ref_audio"]) else matched_cfg["fallback_mp3"])
    )
    return merged


def prepare_tts_text(raw_text: str) -> tuple[str, str]:
    """将群聊/私聊文本清洗为自然口语化的 TTS 输入，并自动判定语种。"""
    text = raw_text or ""
    # 1. 移除图片/CQ标签与多段分隔符转为自然句号停顿
    text = re.sub(r"\[(?:图片|CQ|表情|语音|视频|文件)[^\]]*\]", "", text)
    text = text.replace("|||", "。")
    # 2. 清理 Markdown 语法（代码块、行内反引号、链接、标题列表、粗斜体及双波浪删除线，保留单波浪语气温和度）
    text = re.sub(r"```[\s\S]*?```", "，代码片段，", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\(https?://[^\)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"(?m)^\s{0,3}(?:#{1,6}\s*|[-*•]\s+|>\s*)", "", text)
    text = re.sub(r"\*\*([^\*\n]+)\*\*|__([^_\n]+)__", r"\1\2", text)
    text = re.sub(r"(?<!\*)\*([^\*\n]+)\*(?!\*)|~~([^~\n]+)~~", r"\1\2", text)
    # 3. 移除颜文字、Emoji 与易触发后端 GBK 编码异常的装饰圆点符号（避免误删 12:30 这类时间冒号后的 :3）
    text = re.sub(r"(?<![\dA-Za-z]):3(?![\dA-Za-z])|(?:>_<|QAQ|Orz|\^_\^|\^v\^|qwq|QwQ|awa|AwA)", "", text)
    text = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf•‧●▪▫◆◇]+", "", text)
    # 4. 口语化版本号与带英文单位的数值，避免被英文分词或逐位念出零零
    text = re.sub(
        r"(?<![A-Za-z0-9])v(\d+(?:\.\d+)+)(?![A-Za-z0-9])",
        lambda m: ".".join(m.group(1).split(".")[:2]) if m.group(1).count(".") > 1 else m.group(1),
        text,
        flags=re.I,
    )
    text = re.sub(
        r"(?<![A-Za-z0-9.])(\d+\.\d+)(?!\.\d)版?(?![A-Za-z0-9])",
        lambda m: f"{_decimal_to_cn(m.group(1))}版" if m.group(0).endswith(("版", "V", "v")) else _decimal_to_cn(m.group(1)),
        text,
    )
    text = re.sub(
        r"(\d+(?:\.\d+)?)\s*(GB|MB|KB|TB|GHz|MHz|kHz|Hz|ms|FPS)(?![A-Za-z0-9])",
        lambda m: f"{_decimal_to_cn(m.group(1))}{_UNITS_MAP[m.group(2).upper()]}",
        text,
        flags=re.I,
    )
    # 5. 规范常见中英混用缩写发音（以空格隔离替代逗号，既清晰又不断句）
    acr_pat = r"(?<![A-Za-z0-9])(" + "|".join(sorted(_ACRONYM_MAP.keys(), key=len, reverse=True)) + r")(?![A-Za-z0-9])"
    text = re.sub(acr_pat, lambda m: _ACRONYM_MAP[m.group(1).upper()], text, flags=re.I)
    # 6. 柔和规范连续标点，保留真实情感拟声词（哼、呜、唉、哇）以支撑丰满情感表达
    text = re.sub(r"[~～]+(?=[。！？!?,，\s]|$)", "，", text)
    text = re.sub(r"[~～]+", "，", text)
    text = re.sub(r"\.{2,}|…+", "，", text)
    text = re.sub(r"(?:^|[，,！!。]\s*)(?=(?:哈|嘻){2,})(?:哈|嘻)+(?:[，,！!。\s]+(?=\S)|(?=[^\s哈嘻，,！!。]))", lambda m: "，" if m.group(0).lstrip()[:1] in "，," else "", text)
    # 7. 合并多余空白与重复标点并确保句尾正常收束
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"[，,]+([。！？!?])", r"\1", text)
    text = re.sub(r"([，。！？]){2,}", r"\1", text)
    text = re.sub(r"[，,]\s*$", "。", text)
    if not text:
        return "", "zh"
    if text[-1] not in "。！？!?":
        text += "。"

    # 8. 统一使用 "zh"（配合空格切分的英文字母保持自然停顿，同时防止日韩语误判）
    return text, "zh"


def select_voice_preset(text: str, style: str | None = None, speaker: str | None = None) -> dict:
    """根据指定声线、风格或文本情绪自动选择最贴合的参考音色预设。"""
    table = _get_presets_table(speaker)
    key = _resolve_style_name(style) or _pick_auto_style(text)

    preset = table[key]
    ref_path = preset["ref_audio"] if os.path.exists(preset["ref_audio"]) else preset["fallback_mp3"]
    return {
        "name": key,
        "ref_audio_path": os.path.abspath(ref_path),
        "prompt_text": preset["prompt_text"],
        "prompt_lang": preset["prompt_lang"],
    }


def _convert_wav_to_qq_mp3_clean(wav_path: str, out_mp3: str, tempo: float = 1.0) -> bool:
    """CosyVoice/花火输出专用：轻量 EQ + 响度归一，可选保调轻度变速，不加混响和压缩，保住咬字清晰度。"""
    tempo_prefix = f"atempo={max(0.75, min(1.35, tempo)):.3f}," if abs(tempo - 1.0) >= 0.005 else ""
    af_chain = (
        f"{tempo_prefix}"
        "highpass=f=70,"
        "equalizer=f=250:t=q:w=1.2:g=-1.5,"
        "equalizer=f=3800:t=q:w=1.2:g=+1.0,"
        "loudnorm=I=-16:TP=-1.5:LRA=11,"
        "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.03:stop_periods=-1:stop_duration=0.65:stop_threshold=-42dB,"
        "areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.04,areverse,"
        "alimiter=limit=0.95,"
        "apad=pad_dur=0.5"
    )
    conv_cmd = [
        FFMPEG_EXE, "-y", "-i", wav_path,
        "-af", af_chain,
        "-ar", "44100", "-ac", "2", "-b:a", "160k",
        out_mp3,
    ]
    res = subprocess.run(conv_cmd, capture_output=True, timeout=60)
    return res.returncode == 0 and os.path.exists(out_mp3)


def _convert_wav_to_qq_mp3(wav_path: str, out_mp3: str) -> bool:
    """高保真转码为 44.1kHz 清甜立体声 MP3（切除胸腔泥泞频段、提升二次元泛音与空气感）。"""
    af_chain = (
        "highpass=f=95,"
        "equalizer=f=250:t=q:w=1.2:g=-3.0,"
        "equalizer=f=3800:t=q:w=1.2:g=+2.0,"
        "equalizer=f=11000:t=h:w=1.5:g=+1.5,"
        "compand=attacks=0.02:decays=0.25:points=-90/-90|-42/-30|-24/-18|-10/-8|0/-2:soft-knee=6:gain=1.0,"
        "aecho=0.88:0.75:24|42:0.18|0.10,"
        "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.02,"
        "areverse,silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.04,areverse,"
        "alimiter=limit=0.95"
    )
    conv_cmd = [
        FFMPEG_EXE, "-y", "-i", wav_path,
        "-af", af_chain,
        "-ar", "44100", "-ac", "2", "-b:a", "128k",
        out_mp3,
    ]
    res = subprocess.run(conv_cmd, capture_output=True, timeout=15)
    return res.returncode == 0 and os.path.exists(out_mp3)


# —— 抑扬顿挫层：按句切分，每句单独定音高/语速/温度，句间留气口 ——
_STYLE_PROSODY = {
    "natural": (0.0, 0.0),
    "playful": (0.008, 0.03),
    "gentle": (-0.004, -0.02),
    "tsundere": (0.005, 0.02),
    "sad": (-0.012, -0.05),
    "shy": (-0.008, -0.06),
    "surprised": (0.02, 0.05),
    "lazy": (-0.015, -0.08),
    "angry": (0.012, 0.04),
}


_BREATH_MARKERS = ("就是", "然后", "其实", "反正", "我觉得", "你说", "要是", "不过", "所以", "因为")


def _split_prosody_clauses(text: str) -> list[str]:
    # 逗号也切开：自己控制气口，避免模型在逗号前把尾音拖长；省略号不切，交给合成器
    raw = re.findall(r"[^。！？!?；;，,、]+[。！？!?；;，,、]*", text)
    clauses = [c.strip() for c in raw if c and re.search(r"[\u4e00-\u9fffA-Za-z0-9]", c)]
    merged: list[str] = []
    for c in clauses:
        core = re.sub(r"[。！？!?；;，,、\s]+$", "", c)
        if len(core) < 2 and merged:
            merged[-1] += c
        else:
            merged.append(c)
    # 长句里补一个换气口：在「就是/然后/其实」这类词前断开，像配音演员中途换气
    out: list[str] = []
    for c in merged:
        core = re.sub(r"[。！？!?；;，,、\s]+$", "", c)
        if len(core) >= 18:
            cut = -1
            for m in _BREATH_MARKERS:
                pos = core.find(m)
                if 6 <= pos <= len(core) - 4 and (cut < 0 or pos < cut):
                    cut = pos
            if cut > 0:
                out.append(c[:cut].strip())
                out.append(c[cut:].strip())
                continue
        out.append(c)
    return out


_TURN_WORDS = ("但是", "不过", "可是", "然后", "所以", "因为", "而且", "结果", "其实", "反正", "要是", "如果")


def _clause_gap_ms(clause: str, style: str | None = None, next_clause: str | None = None) -> int:
    """按标点、句长、下一句是不是转折词、以及当下情绪来定气口，不掷骰子。"""
    if clause.endswith(("！", "!")):
        base = 360
    elif clause.endswith(("？", "?")):
        base = 400
    elif clause.endswith(("…",)):
        base = 440
    elif clause.endswith(("；", ";")):
        base = 340
    elif clause.endswith(("。",)):
        base = 380
    elif clause.endswith(("，", ",", "、")):
        base = 210
    else:
        base = 220

    core = re.sub(r"[。！？!?；;，,、\s]+$", "", clause)
    if len(core) >= 18:
        base += 30          # 长句后面多喘一口
    if next_clause and next_clause.startswith(_TURN_WORDS):
        base += 40          # 转折、因果前停一下，听着像在想
    if next_clause and next_clause.endswith(("？", "?")):
        base += 20          # 问句前留一点期待

    resolved = _resolve_style_name(style) or "natural"
    factor = {"sad": 1.15, "lazy": 1.15, "gentle": 1.1, "playful": 0.9, "angry": 0.85}.get(resolved, 1.0)
    return int(base * factor)


def _prosody_pitch_enabled() -> bool:
    """data/voice_engine.json 里的 prosody_pitch 控制逐句变调（关掉可对比是否更自然）。"""
    try:
        with open(ENGINE_CFG, "r", encoding="utf-8") as f:
            return bool(json.load(f).get("prosody_pitch", True))
    except Exception:
        return True


def _clause_profile(clause: str, style: str | None) -> dict:
    """根据标点+情绪给出这一句的音高、语速和采样温度。"""
    resolved = _resolve_style_name(style) or "natural"
    pitch_bias, speed_bias = _STYLE_PROSODY.get(resolved, (0.0, 0.0))
    pitch, speed, temp = 1.0 + pitch_bias, 1.0 + speed_bias, 0.84
    if clause.endswith(("！", "!")):
        pitch += 0.012
        speed += 0.02
        temp = 0.90
    elif clause.endswith(("？", "?")):
        pitch += 0.008
        temp = 0.87
    elif clause.endswith(("…",)):
        speed -= 0.05
        pitch -= 0.004
    elif clause.endswith(("，", ",")):
        speed -= 0.01
    if not _prosody_pitch_enabled():
        pitch = 1.0
    else:
        # 变调幅度折半，留一点起伏又不至于失真
        pitch = 1.0 + (pitch - 1.0) * 1.6
    return {"pitch": round(pitch, 4), "speed": round(speed, 3), "temp": temp}


def _sovits_tts_raw(clause: str, eff_preset: dict, speed: float, temperature: float, out_wav: str) -> bool:
    # 句尾标点交给拼接层控制气口，不让模型自己把尾音拖长
    clause = re.sub(r"[，,、；;\s]+$", "", clause) or clause
    aux_paths = [
        p for p in eff_preset.get("aux_refs", [])
        if p and os.path.exists(p) and p != eff_preset["ref_audio_path"]
    ]
    payload = {
        "text": clause,
        "text_lang": "zh",
        "ref_audio_path": eff_preset["ref_audio_path"],
        "aux_ref_audio_paths": aux_paths,
        "prompt_lang": eff_preset["prompt_lang"],
        "prompt_text": eff_preset["prompt_text"],
        "text_split_method": "cut2",
        "batch_size": 1,
        "top_k": eff_preset.get("top_k", 12),
        "top_p": eff_preset.get("top_p", 0.88),
        "temperature": temperature,
        "repetition_penalty": eff_preset.get("repetition_penalty", 1.32),
        "speed_factor": round(max(0.75, min(1.35, speed)), 2),
        "fragment_interval": 0.12,
        "parallel_infer": True,
        "media_type": "wav",
        "streaming_mode": False,
    }
    req = urllib.request.Request(
        SOVITS_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with _DIRECT_OPENER.open(req, timeout=60) as resp:
            data = resp.read()
        with open(out_wav, "wb") as wf:
            wf.write(data)
        return os.path.getsize(out_wav) > 2000
    except Exception as err:
        print(f"[voice_engine] 分句合成失败: {err}")
        return False


def _shift_and_normalize(src_wav: str, dst_wav: str, pitch: float, rate: int = 32000) -> bool:
    """音高微调（保持时长）+ 掐头去尾的静音，避免拼接后出现空白段。"""
    if abs(pitch - 1.0) < 0.0005:
        af = f"aresample={rate}"
    else:
        af = f"asetrate={int(rate * pitch)},aresample={rate},atempo={1.0 / pitch:.6f}"
    af += (
        ",silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05"
        ",areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.08,areverse"
    )
    cmd = [FFMPEG_EXE, "-y", "-i", src_wav, "-af", af, "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", dst_wav]
    res = subprocess.run(cmd, capture_output=True, timeout=30)
    return res.returncode == 0 and os.path.exists(dst_wav)


def _ensure_breath_wav(rate: int = 32000) -> str | None:
    """合成一小段气声（粉噪过滤成呼吸感），缓存复用。"""
    path = os.path.join(CACHE_DIR, f"breath_soft_{rate}.wav")
    if os.path.exists(path) and os.path.getsize(path) > 4000:
        return path
    af = (
        "highpass=f=380,lowpass=f=4200,"
        "afade=t=in:st=0:d=0.09,afade=t=out:st=0.26:d=0.10,"
        "volume=0.5"
    )
    cmd = [
        FFMPEG_EXE, "-y", "-f", "lavfi", "-i", f"anoisesrc=color=pink:duration=0.36:amplitude=0.5:r={rate}",
        "-af", af, "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", path,
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=20)
    except Exception:
        return None
    return path if os.path.exists(path) and os.path.getsize(path) > 4000 else None


def _concat_with_gaps(files: list[str], gaps_ms: list[float], out_wav: str, rate: int = 32000, breath_wav: str | None = None) -> bool:
    import array
    import wave

    breath = b""
    if breath_wav and os.path.exists(breath_wav):
        try:
            with wave.open(breath_wav, "rb") as bw:
                breath = bw.readframes(bw.getnframes())
        except Exception:
            breath = ""

    try:
        with wave.open(out_wav, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(rate)
            for i, path in enumerate(files):
                with wave.open(path, "rb") as w:
                    out.writeframes(w.readframes(w.getnframes()))
                if i < len(files) - 1:
                    gap_samples = int(rate * gaps_ms[i] / 1000)
                    gap_bytes = b"\x00\x00" * gap_samples
                    # 气口够长就垫一点气声，像换气
                    if breath and gap_samples >= int(0.15 * rate):
                        try:
                            lead = int(0.02 * rate)
                            avail = gap_samples - lead
                            n = min(avail, len(breath) // 2)
                            seg = array.array("h", breath[: n * 2])
                            padded = array.array("h", b"\x00\x00" * gap_samples)
                            for k in range(n):
                                v = int(seg[k] * 0.22)
                                padded[lead + k] = max(-32768, min(32767, v))
                            gap_bytes = padded.tobytes()
                        except Exception:
                            pass
                    out.writeframes(gap_bytes)
        return os.path.exists(out_wav)
    except Exception as err:
        print(f"[voice_engine] 拼接失败: {err}")
        return False


def _synthesize_prosody(clean_text: str, style: str | None, speed: float, out_mp3: str, speaker: str | None = None) -> str | None:
    """整段按句合成，逐句变化音高/语速，句间留气口，做出真人抑扬顿挫。"""
    clauses = _split_prosody_clauses(clean_text)
    if len(clauses) < 2:
        return None

    preset = select_voice_preset(clean_text, style=style, speaker=speaker)
    if not os.path.exists(preset["ref_audio_path"]):
        return None
    eff_preset = _refine_preset(clean_text, preset, explicit_style=style, speaker=speaker)
    base_speed = speed * eff_preset.get("speed_mul", 1.0)

    stamp = int(time.time() * 1000)
    temp_files: list[str] = []
    shifted: list[str] = []
    gaps: list[float] = []
    ok_all = True
    total = len(clauses)
    for idx, clause in enumerate(clauses):
        prof = _clause_profile(clause, style)
        # 句间起伏：开头稍快一点、收尾稍微放慢，中间加一点点随机抖动，别每句同一个速率
        if total > 1:
            pos = idx / (total - 1)
            contour = 1.02 - 0.05 * pos  # 1.02 → 0.97
        else:
            contour = 1.0
        clause_speed = base_speed * prof["speed"] * contour
        clause_temp = prof["temp"]
        raw_wav = os.path.join(CACHE_DIR, f"p_{stamp}_{idx}_raw.wav")
        s16_wav = os.path.join(CACHE_DIR, f"p_{stamp}_{idx}_s16.wav")
        temp_files += [raw_wav, s16_wav]
        if not _sovits_tts_raw(clause, eff_preset, clause_speed, clause_temp, raw_wav):
            ok_all = False
            break
        # 花火使用双模型精炼原声，不做 asetrate 人工变调以防引入金属/电音感
        clause_pitch = 1.0 if _resolve_speaker(speaker) == "hanabi" else prof["pitch"]
        if not _shift_and_normalize(raw_wav, s16_wav, clause_pitch):
            ok_all = False
            break
        shifted.append(s16_wav)
        nxt = clauses[idx + 1] if idx + 1 < total else None
        gaps.append(_clause_gap_ms(clause, style, nxt))

    joined = os.path.join(CACHE_DIR, f"p_{stamp}_joined.wav")
    tightened = os.path.join(CACHE_DIR, f"p_{stamp}_tight.wav")
    try:
        if ok_all and _concat_with_gaps(shifted, gaps, joined, breath_wav=_ensure_breath_wav()):
            src = joined
            # 把句内异常过长停顿收窄到 0.58s 以内，既保留真人换气感，又杜绝几秒空白
            cap = (
                "silenceremove=stop_periods=-1:stop_duration=0.58:stop_threshold=-42dB,"
                "aresample=32000"
            )
            r = subprocess.run(
                [FFMPEG_EXE, "-y", "-i", joined, "-af", cap, "-ac", "1", "-ar", "32000", "-c:a", "pcm_s16le", tightened],
                capture_output=True,
                timeout=30,
            )
            if r.returncode == 0 and os.path.exists(tightened) and os.path.getsize(tightened) > 4000:
                src = tightened
            if _convert_wav_to_qq_mp3_clean(src, out_mp3):
                return out_mp3
    finally:
        for path in temp_files + [joined, tightened]:
            if os.path.exists(path):
                try:
                    os.remove(path)
                except Exception:
                    pass
    return None


def _is_japanese_or_irodori(text: str, speaker: str | None = None, style: str | None = None) -> bool:
    """判断是否应路由至 Irodori-TTS v5 日语/耳语 ASMR 扩展通道。"""
    if speaker and speaker.strip().lower() in IRODORI_SPEAKER_KEYS:
        return True
    if style and style.strip().lower() in ("asmr", "whisper", "耳语", "日语"):
        return True
    if not text:
        return False
    if re.search(r"<(?:whisper|soft|slow)>|\[(?:whisper|asmr|耳语)\]", text, re.IGNORECASE):
        return True
    # 含平假名/片假名即视为日语台词
    if re.search(r"[\u3040-\u309F\u30A0-\u30FF]", text):
        return True
    return False


def _check_irodori_tail_cutoff(wav_path: str) -> tuple[bool, float]:
    """Irodori v5 尾音截断质检：最后完整 50ms 帧 RMS 若高于峰值 RMS - 35dB，判定为疑似吞尾音。"""
    try:
        import math
        import struct
        import wave
        with wave.open(wav_path, "rb") as wf:
            sr = wf.getframerate()
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            raw = wf.readframes(wf.getnframes())
        if sw != 2 or not raw:
            return False, 0.0
        samples = struct.unpack(f"<{len(raw) // 2}h", raw)
        if n_ch > 1:
            samples = samples[::n_ch]
        dur = len(samples) / float(sr)
        if dur < 0.3:
            return True, dur
        frame_n = max(1, int(sr * 0.05))
        n_frames = len(samples) // frame_n
        if n_frames < 2:
            return False, dur
        peak_rms = 1e-9
        last_rms = 1e-9
        for i in range(n_frames):
            seg = samples[i * frame_n : (i + 1) * frame_n]
            rms = math.sqrt(sum(s * s for s in seg) / float(frame_n)) / 32768.0
            if rms > peak_rms:
                peak_rms = rms
            if i == n_frames - 1:
                last_rms = rms
        if peak_rms <= 1e-6:
            return True, dur
        db_diff = 20.0 * math.log10(max(last_rms, 1e-9) / peak_rms)
        return (db_diff > -35.0), dur
    except Exception:
        return False, 0.0


def _convert_wav_to_asmr_mp3(wav_path: str, out_mp3: str) -> bool:
    """保留耳语/ASMR 细腻气音与空间感，不切静音，仅做轻柔淡入与防削波限幅。"""
    af_chain = "highpass=f=45,afade=t=in:st=0:d=0.015,loudnorm=I=-18:TP=-1.5:LRA=14,alimiter=limit=0.95,apad=pad_dur=0.25"
    conv_cmd = [
        FFMPEG_EXE, "-y", "-i", wav_path,
        "-af", af_chain,
        "-ar", "48000", "-ac", "2", "-b:a", "192k",
        out_mp3,
    ]
    res = subprocess.run(conv_cmd, capture_output=True, timeout=25)
    return res.returncode == 0 and os.path.exists(out_mp3)


def synthesize_japanese_irodori(
    text: str,
    style: str | None = None,
    out_mp3: str | None = None,
    speaker: str | None = None,
    seed: int | None = None,
    instructions: str | None = None,
) -> str | None:
    """通过本地 speech.cpp (Vulkan GPU) + Irodori-TTS v5 合成日语台词或贴耳 ASMR。"""
    if not os.path.exists(SPEECH_CPP_EXE):
        print(f"[voice_engine] speech.exe 不存在: {SPEECH_CPP_EXE}")
        return None
    raw_text = (text or "").strip()
    if not raw_text:
        return None

    os.makedirs(CACHE_DIR, exist_ok=True)
    if not out_mp3:
        out_mp3 = os.path.join(CACHE_DIR, f"irodori_{int(time.time() * 1000)}.mp3")

    # 若未显式写 Irodori 标签，按 style/speaker 自动包裹合适的表达标签
    sp_low = (speaker or "").strip().lower()
    st_low = (_resolve_style_name(style) or (style or "")).strip().lower()
    has_tag = bool(re.search(r"<(?:whisper|soft|slow)>|\[[a-z,\s-]+\]", raw_text, re.IGNORECASE))
    prompt_text = raw_text
    if not has_tag:
        if sp_low in ("whisper", "asmr", "耳语") or st_low in ("whisper", "asmr"):
            prompt_text = f"<whisper>[gentle, breathy]{raw_text}</whisper>"
        elif st_low in ("shy", "gentle"):
            prompt_text = f"<soft>[gentle, breathy]{raw_text}</soft>"
        elif st_low == "playful":
            prompt_text = f"[cheerful, playful]{raw_text}"
        elif st_low == "tsundere":
            prompt_text = f"[playfully teasing]{raw_text}"
        elif st_low == "lazy":
            prompt_text = f"<soft>[sleepy, soft]{raw_text}</soft>"

    use_voice_file = os.path.exists(IRODORI_VOICE_GGUF)
    seeds = [seed] if seed is not None else [random.randint(1, 9999), random.randint(10000, 99999), random.randint(100000, 999999)]
    best_wav = None
    tmp_wavs: list[str] = []

    try:
        for idx, sd in enumerate(seeds):
            wav_path = os.path.join(CACHE_DIR, f"irodori_{int(time.time() * 1000)}_{idx}.wav")
            tmp_wavs.append(wav_path)
            cmd = [
                SPEECH_CPP_EXE, "tts", IRODORI_MODEL,
                "--device", IRODORI_DEVICE,
                "--codec-decoder", "w768-48k",
                "--seed", str(sd),
                "-o", wav_path,
            ]
            if use_voice_file:
                cmd.extend(["--add-voice", f"xinghui={IRODORI_VOICE_GGUF}", "--voice", "xinghui"])
            else:
                cmd.extend([
                    "--voice", "none",
                    "--voice-caption", "若い女の子の、甘くてかわいい少し小悪魔なアニメ声。",
                ])
            if instructions:
                cmd.extend(["--instructions", instructions])
            cmd.extend(["--", prompt_text])

            env = os.environ.copy()
            res = subprocess.run(cmd, capture_output=True, timeout=120, env=env)
            if res.returncode != 0 or not os.path.exists(wav_path) or os.path.getsize(wav_path) < 4000:
                err_msg = res.stderr.decode("utf-8", errors="replace")[:300]
                print(f"[voice_engine] Irodori 合成失败 (seed={sd}): {err_msg}")
                continue
            cutoff, dur = _check_irodori_tail_cutoff(wav_path)
            best_wav = wav_path
            if not cutoff:
                print(f"[voice_engine] Irodori 合成通过 QA (seed={sd}, dur={dur:.2f}s)")
                break
            print(f"[voice_engine] Irodori 检测到疑似吞尾音，换 seed 重试 (seed={sd}, dur={dur:.2f}s)")

        if best_wav and os.path.exists(best_wav):
            if _convert_wav_to_asmr_mp3(best_wav, out_mp3):
                return out_mp3
    except Exception as err:
        print(f"[voice_engine] Irodori 合成异常: {err}")
    finally:
        for p in tmp_wavs:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
    return None


def synthesize_speech(
    text: str,
    style: str | None = None,
    speed: float = 1.0,
    out_mp3: str | None = None,
    voice: str = "zh-CN-XiaoyiNeural",
    speaker: str | None = None,
) -> str | None:
    """优先使用本地双引擎合成：日语/耳语ASMR 自动走 Irodori-TTS v5，中文走 GPT-SoVITS/CosyVoice，失败回退 edge_tts。"""
    if _is_japanese_or_irodori(text, speaker=speaker, style=style) and os.path.exists(SPEECH_CPP_EXE):
        got_ja = synthesize_japanese_irodori(text, style=style, out_mp3=out_mp3, speaker=speaker)
        if got_ja:
            return got_ja
        print("[voice_engine] Irodori-TTS v5 未产出音频，回退主通道")

    clean_text, text_lang = prepare_tts_text(text)
    if not clean_text:
        return None

    os.makedirs(CACHE_DIR, exist_ok=True)
    if not out_mp3:
        out_mp3 = os.path.join(CACHE_DIR, f"sovits_{int(time.time() * 1000)}.mp3")

    eff_speaker = _resolve_speaker(speaker)
    eng_mode = _engine_mode()
    if eng_mode in ("indextts", "indextts25", "indextts2.5") and eff_speaker in ("eshili", "march7"):
        try:
            got = _synthesize_indextts(clean_text, style, speed, out_mp3)
            if got:
                return got
            print("[voice_engine] IndexTTS-2.5 未产出音频，无缝回退 CosyVoice3")
        except Exception as err:
            print(f"[voice_engine] IndexTTS-2.5 合成失败，回退 CosyVoice3: {err}")
        try:
            got = _synthesize_cosyvoice(clean_text, style, speed, out_mp3)
            if got:
                return got
        except Exception as err:
            print(f"[voice_engine] CosyVoice3 回退失败，转 SoVITS: {err}")

    if eng_mode == "cosyvoice" and eff_speaker in ("eshili", "march7"):
        try:
            got = _synthesize_cosyvoice(clean_text, style, speed, out_mp3)
            if got:
                return got
            print("[voice_engine] CosyVoice 未产出音频，回退 SoVITS")
        except Exception as err:
            print(f"[voice_engine] CosyVoice 合成失败，回退 SoVITS: {err}")

    # 花火为满血双模型，直接走整段一气呵成推理，避免按逗号切分硬拼导致前后跳调与卡顿
    if _engine_mode() == "sovits" and eff_speaker == "march7":
        _ensure_sovits_weights(eff_speaker)
        try:
            got = _synthesize_prosody(clean_text, style, speed, out_mp3, speaker=eff_speaker)
            if got:
                return got
        except Exception as err:
            print(f"[voice_engine] 抑扬顿挫合成失败，回退整段: {err}")

    _ensure_sovits_weights(eff_speaker)
    preset = select_voice_preset(text, style=style, speaker=eff_speaker)
    if os.path.exists(preset["ref_audio_path"]):
        temp_wav = os.path.join(CACHE_DIR, f"temp_{int(time.time() * 1000)}.wav")
        part_wavs: list[str] = []
        try:
            eff_preset = _refine_preset(text, preset, explicit_style=style, speaker=eff_speaker)
            eff_speed = round(max(0.75, min(1.35, speed * eff_preset.get("speed_mul", 1.0))), 2)
            aux_paths = [
                p for p in eff_preset.get("aux_refs", [])
                if p and os.path.exists(p) and p != eff_preset["ref_audio_path"]
            ]

            def _infer_one(seg_text: str, split_method: str, dst_wav: str) -> bool:
                payload = {
                    "text": seg_text,
                    "text_lang": text_lang,
                    "ref_audio_path": eff_preset["ref_audio_path"],
                    "aux_ref_audio_paths": aux_paths,
                    "prompt_lang": eff_preset["prompt_lang"],
                    "prompt_text": eff_preset["prompt_text"],
                    "text_split_method": split_method,
                    "batch_size": 1,
                    "top_k": eff_preset.get("top_k", 14),
                    "top_p": eff_preset.get("top_p", 0.92),
                    "temperature": eff_preset.get("temperature", 0.84),
                    "repetition_penalty": eff_preset.get("repetition_penalty", 1.30),
                    "speed_factor": eff_speed,
                    "fragment_interval": 0.28 if eff_speaker == "hanabi" else 0.12,
                    "parallel_infer": True,
                    "media_type": "wav",
                    "streaming_mode": False,
                }
                req = urllib.request.Request(
                    SOVITS_URL,
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    method="POST",
                )
                with _DIRECT_OPENER.open(req, timeout=45) as resp:
                    if resp.status == 200:
                        with open(dst_wav, "wb") as wf:
                            wf.write(resp.read())
                        return os.path.exists(dst_wav) and os.path.getsize(dst_wav) > 2000
                return False

            if eff_speaker == "hanabi":
                # 仅按完整句末标点切分（绝不切逗号），避免单次合成过长导致后半句赶进度飙车
                raw_sents = re.findall(r"[^。！？!?]+[。！？!?]*", clean_text)
                sents: list[str] = []
                for s in (x.strip() for x in raw_sents):
                    if not s or not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", s):
                        continue
                    core_len = len(re.sub(r"[。！？!?，,、；;\s]+", "", s))
                    if core_len < 4 and sents:
                        sents[-1] += s
                    else:
                        sents.append(s)
                if len(sents) >= 2:
                    stamp = int(time.time() * 1000)
                    cleaned_parts: list[str] = []
                    all_ok = True
                    for i, s in enumerate(sents):
                        r_wav = os.path.join(CACHE_DIR, f"h_{stamp}_{i}_r.wav")
                        c_wav = os.path.join(CACHE_DIR, f"h_{stamp}_{i}_c.wav")
                        part_wavs.extend([r_wav, c_wav])
                        if not _infer_one(s, "cut0", r_wav):
                            all_ok = False
                            break
                        trim_af = (
                            "aresample=32000,"
                            "silenceremove=start_periods=1:start_threshold=-48dB:start_silence=0.04,"
                            "areverse,silenceremove=start_periods=1:start_threshold=-48dB:start_silence=0.05,areverse"
                        )
                        tr = subprocess.run(
                            [FFMPEG_EXE, "-y", "-i", r_wav, "-af", trim_af, "-ac", "1", "-ar", "32000", "-c:a", "pcm_s16le", c_wav],
                            capture_output=True,
                            timeout=20,
                        )
                        if tr.returncode != 0 or not os.path.exists(c_wav):
                            all_ok = False
                            break
                        cleaned_parts.append(c_wav)
                    if all_ok and _concat_with_gaps(cleaned_parts, [300] * (len(cleaned_parts) - 1), temp_wav, rate=32000, breath_wav=None):
                        if _convert_wav_to_qq_mp3_clean(temp_wav, out_mp3, tempo=0.93):
                            return out_mp3

            if _infer_one(clean_text, "cut2" if eff_speaker == "hanabi" else "cut5", temp_wav):
                post_tempo = 0.93 if eff_speaker == "hanabi" else 1.0
                if _convert_wav_to_qq_mp3_clean(temp_wav, out_mp3, tempo=post_tempo):
                    return out_mp3
        except Exception as err:
            print(f"[voice_engine] SoVITS 合成失败，准备回退 edge_tts: {err}")
        finally:
            for p_tmp in [temp_wav] + part_wavs:
                if os.path.exists(p_tmp):
                    try:
                        os.remove(p_tmp)
                    except Exception:
                        pass

    # 兜底回退：edge_tts
    try:
        out_dir = os.path.join(BASE_DIR, "data")
        os.makedirs(out_dir, exist_ok=True)
        fallback_path = out_mp3 or os.path.join(out_dir, f"tts_{int(time.time() * 1000)}.mp3")
        cmd = [
            sys.executable, "-m", "edge_tts",
            "--voice", voice,
            "--rate", "+15%",
            "--pitch", "+12Hz",
            "--text", clean_text,
            "--write-media", fallback_path,
        ]
        ret = subprocess.run(cmd, capture_output=True, timeout=20)
        if ret.returncode == 0 and os.path.exists(fallback_path):
            return fallback_path
        print(f"[TTS生成报错] code={ret.returncode}, err={ret.stderr.decode('utf-8', errors='replace')}")
    except Exception as e:
        print(f"[TTS生成异常] {e}")
    return None


_WHISPER_MODEL = None
_SENSEVOICE_RECOGNIZER = None
_SENSEVOICE_DIR = os.path.join(os.getenv("TTS_HOME") or str(xc.ROOT / "tts"), "asr/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17")
_SENSEVOICE_MODEL = os.path.join(_SENSEVOICE_DIR, "model.int8.onnx")
_SENSEVOICE_TOKENS = os.path.join(_SENSEVOICE_DIR, "tokens.txt")


def _get_sensevoice():
    """惰性加载阿里 SenseVoiceSmall INT8 ONNX（CPU ~120ms 极速、0 显存、中英日粤高精识别）。"""
    global _SENSEVOICE_RECOGNIZER
    if _SENSEVOICE_RECOGNIZER is not None:
        return _SENSEVOICE_RECOGNIZER
    if os.path.isfile(_SENSEVOICE_MODEL) and os.path.isfile(_SENSEVOICE_TOKENS):
        try:
            import sherpa_onnx
            _SENSEVOICE_RECOGNIZER = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=_SENSEVOICE_MODEL,
                tokens=_SENSEVOICE_TOKENS,
                num_threads=4,
                use_itn=True,
                language="auto",
                provider="cpu",
            )
            return _SENSEVOICE_RECOGNIZER
        except Exception as exc:
            print(f"[voice_engine] SenseVoice 加载回退 Whisper: {exc}")
    return None


def transcribe_audio(audio_path: str, language: str = "zh") -> str:
    """高精极速语音转写：优先 SenseVoiceSmall INT8 (CPU ~120ms, 0显存)，缺失时回退 faster-whisper-small。"""
    global _WHISPER_MODEL
    if not audio_path or not os.path.exists(audio_path):
        return ""
    try:
        import numpy as np

        raw = subprocess.check_output(
            [FFMPEG_EXE, "-y", "-i", audio_path, "-ar", "16000", "-ac", "1", "-f", "s16le", "-"],
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        if not raw:
            return ""
        audio_np = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if len(audio_np) < 1600:
            return ""

        # 1. 优先 SenseVoiceSmall INT8 ONNX（中文口语识别率与速度全面吊打 Whisper-small）
        sv = _get_sensevoice()
        if sv is not None:
            try:
                stream = sv.create_stream()
                stream.accept_waveform(16000, audio_np)
                sv.decode_stream(stream)
                txt = (stream.result.text or "").strip()
                if txt:
                    return txt
            except Exception as sv_err:
                print(f"[voice_engine] SenseVoice 推理回退 Whisper: {sv_err}")

        # 2. 回退本地 CPU int8 faster-whisper-small（beam_size=1 极速防卡顿）
        from faster_whisper import WhisperModel
        if _WHISPER_MODEL is None:
            _WHISPER_MODEL = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=6, local_files_only=True)

        segs, _ = _WHISPER_MODEL.transcribe(
            audio_np,
            language=language,
            beam_size=1,
            condition_on_previous_text=False,
            vad_filter=(len(audio_np) > 16000 * 8),
            initial_prompt="以下是中国年轻人的普通话日常口语对话。",
        )
        return "".join(s.text for s in segs).strip()
    except Exception as e:
        print(f"[voice_engine] 语音转写异常: {e}")
        return ""

