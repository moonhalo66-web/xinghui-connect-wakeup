# -*- coding: utf-8 -*-
r"""
星辉核心不变量自动化回归测试集 (Regression Check v1)
===================================================
把踩过的坑和系统铁律固化为确定性自动化测试，改完代码一键跑全绿，永不复发旧 Bug：
1. 核心模块语法完整性 (py_compile)
2. speak.py 文件 URI 转义与含 %/#/? 文件安全暂存上传
3. memory_pre_hook.py 隐私防串台（白名单放行、其他 AI 与黑名单屏蔽）
4. active_brain.json 配置结构合法性
5. reflex_cache.py 0-Token 条件反射精准匹配与不误伤普通闲聊
6. night_self_evolve.py 夜间自省报告生成通路
"""
from __future__ import annotations

import json
import os
import py_compile
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

BASE_DIR = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, BASE_DIR)
SCRIPTS_DIR = str(Path(__file__).resolve().parent)
_temp = tempfile.TemporaryDirectory()
os.environ["XINGHUI_BASE_DIR"] = _temp.name
import xh_config as xc

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, fn) -> None:
    try:
        detail = fn() or "ok"
        RESULTS.append((name, True, str(detail)))
    except Exception as exc:
        RESULTS.append((name, False, f"{type(exc).__name__}: {exc}"))


def test_syntax() -> str:
    targets = [
        os.path.join(BASE_DIR, "xinghui_qq_bot.py"),
        os.path.join(BASE_DIR, "xinghui_cli.py"),
        os.path.join(BASE_DIR, "web_console.py"),
        os.path.join(BASE_DIR, "mcp_bridge.py"),
        os.path.join(BASE_DIR, "gateway", "protocol.py"),
        os.path.join(BASE_DIR, "gateway", "http_app.py"),
        os.path.join(BASE_DIR, "gateway", "plugins_hook.py"),
        os.path.join(BASE_DIR, "plugin_api.py"),
        os.path.join(BASE_DIR, "plugin_manager.py"),
        os.path.join(BASE_DIR, "speak.py"),
        os.path.join(BASE_DIR, "reflex_cache.py"),
        os.path.join(BASE_DIR, "weather_service.py"),
        os.path.join(BASE_DIR, "reminder_daemon.py"),
        os.path.join(SCRIPTS_DIR, "memory_pre_hook.py"),
        os.path.join(SCRIPTS_DIR, "night_self_evolve.py"),
    ]
    for p in targets:
        py_compile.compile(p, doraise=True)
    return f"{len(targets)} core files compiled"


def test_speak_uri_escape() -> str:
    import speak
    uri = speak._safe_file_uri(str(xc.ROOT / "scratch/Codex_100%测试 #1.md"))
    assert "%25" in uri, f"percent not escaped: {uri}"
    assert "%23" in uri, f"hash not escaped: {uri}"
    assert uri.startswith("file:///"), f"bad prefix: {uri}"

    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "demo_100%#ok.txt")
        with open(src, "w", encoding="utf-8") as f:
            f.write("hello")
        staged, safe_name = speak._safe_upload_file(src, "demo_100%#ok.txt")
        assert "%" not in staged and "#" not in staged, f"unsafe staged path: {staged}"
        assert "%" not in safe_name and "#" not in safe_name, f"unsafe display name: {safe_name}"
        assert os.path.exists(staged), "staged file missing"
    return "URI escape & safe stage verified"


def test_memory_pre_hook_isolation() -> str:
    import memory_pre_hook as mph
    assert mph._doc_allowed("星辉记忆", "正常内容", "global", "xinghui") is True
    assert mph._doc_allowed("汐月专属日志", "内容", "global", "") is False
    assert mph._doc_allowed("测试", "内容", "global", "agent:xiyue") is False
    assert mph._doc_allowed("其他项目", "内容", "project:unknown_other", "") is False
    return "scope & cross-AI blocklist verified"


def test_active_brain_json() -> str:
    cfg = json.loads((xc.CODE / "config.example.json").read_text(encoding="utf-8"))
    cfg.update(owner_qq=11001, bot_qq=11002, weather_group_id=200000001)
    xc.validate(cfg, check_backend=False)
    xc.CONFIG.write_text(json.dumps(cfg), encoding="utf-8")
    return "isolated configuration"


def test_reflex_cache_safety() -> str:
    import reflex_cache
    # 非主人或群聊绝不触发
    assert reflex_cache.try_reflex("查电量", is_owner=False, is_private=True) is None
    assert reflex_cache.try_reflex("查电量", is_owner=True, is_private=False) is None
    # 普通闲聊绝不误触发
    assert reflex_cache.try_reflex("今天天气不错电量够用吗", is_owner=True, is_private=True) is None
    # 精确口令命中
    with patch.object(reflex_cache, "_run_ps", return_value="90|True|False|False|0|0"):
        bat = reflex_cache.try_reflex("查电量", is_owner=True, is_private=True)
    assert bat and "0-Token" in bat and "%" in bat, f"unexpected battery reflex: {bat}"
    return "guard & battery reflex verified"


def test_night_self_evolve() -> str:
    import night_self_evolve as nse
    rep = nse.run_self_evolve()
    assert "星辉夜间自省与修复提案" in rep
    assert os.path.exists(nse.REPORT_PATH)
    return "evolve report generated"


def test_group_weather_service() -> str:
    import reflex_cache
    txt = "本地 测试天气"
    # 非天气订阅群绝不触发
    assert reflex_cache.try_group_reflex("天气", 999999999) is None
    # 普通聊天绝不误触发
    assert reflex_cache.try_group_reflex("今天天气真好我想去打游戏", 200000001) is None
    # 天气订阅群精确口令命中
    reflex_cache._last_group_weather_ts.clear()
    with patch.object(reflex_cache, "_handle_local_weather", return_value=txt):
        g_rep = reflex_cache.try_group_reflex("天气", 200000001)
    assert g_rep and "本地" in g_rep and "主人" not in g_rep, f"bad group reflex: {g_rep}"
    return "offline group weather dispatch verified"


def main() -> int:
    check("1. 核心脚本语法编译", test_syntax)
    check("2. speak.py URI转义与%文件名防吞", test_speak_uri_escape)
    check("3. memory_pre_hook 隐私防串台", test_memory_pre_hook_isolation)
    check("4. active_brain.json 结构校验", test_active_brain_json)
    check("5. reflex_cache 0-Token条件反射", test_reflex_cache_safety)
    check("6. night_self_evolve 夜间自省通路", test_night_self_evolve)
    check("7. 天气订阅群本地天气预报与群反射", test_group_weather_service)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    for name, ok, detail in RESULTS:
        icon = "PASS" if ok else "FAIL"
        print(f"[{icon}] {name}: {detail}")
    print(f"=== Regression Summary: {passed}/{len(RESULTS)} passed ===")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
