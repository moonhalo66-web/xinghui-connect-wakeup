# -*- coding: utf-8 -*-
r"""
星辉轻量级「夜间自省与补丁提案引擎」 (Heuristic Self-Evolve v1)
=================================================================
只读扫描近 24 小时核心日志中的报错、超时、失败发送与异常模式，
自动聚合并生成结构化的修复提案写入 `data/daily_evolve_report.md`，
绝不擅自修改生产代码——等主人审阅点头后再一键合入！
"""
from __future__ import annotations

import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import xh_config as xc

import collections
import datetime
import os
import re

BASE_DIR = str(xc.ROOT)
REPORT_PATH = os.path.join(BASE_DIR, "data", "daily_evolve_report.md")

LOG_SOURCES = [
    ("qq_bot_err", os.path.join(BASE_DIR, "logs", "qq_bot_err.log")),
    ("data_qq_err", os.path.join(BASE_DIR, "data", "qq_bot_err.log")),
    ("qq_bot_out", os.path.join(BASE_DIR, "logs", "qq_bot_out.log")),
    ("data_qq_out", os.path.join(BASE_DIR, "data", "qq_bot_out.log")),
]

ERROR_RE = re.compile(
    r"(Traceback|Error:|Exception:|失败|超时|timed out|识别URL失败|retcode.*?(?:100|200|1200)|\[错误\]|CRITICAL)",
    re.I,
)

# 已知高频模式 → 自动给出具体工程修复建议
SUGGESTIONS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"识别URL失败|uri=", re.I), "检查 file:// URI 特殊字符（%/#/?）转义与 _safe_upload_file 暂存路径。"),
    (re.compile(r"timed out|TimeoutError|超时", re.I), "检查对应外部接口/OneBot 超时阈值与重试退避策略。"),
    (re.compile(r"ConnectionRefused|WinError 10061|不可达", re.I), "确认 NapCat 与本地记忆服务 守护进程在线状态。"),
    (re.compile(r"PermissionError|WinError 32|被另一个进程", re.I), "改为原子写入（写 .tmp 再 os.replace）并增加短重试。"),
    (re.compile(r"JSONDecodeError|Expecting value", re.I), "对空响应/半截 JSON 增加防御性解析与日志截断。"),
]


def _normalize_sig(line: str) -> str:
    s = re.sub(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?", "", line)
    s = re.sub(r"\b\d{5,}\b", "<ID>", s)
    s = re.sub(r"0x[0-9a-fA-F]+", "<HEX>", s)
    return re.sub(r"\s+", " ", s).strip()[:120]


def run_self_evolve(max_tail_bytes: int = 350_000) -> str:
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    counter: collections.Counter[str] = collections.Counter()
    samples: dict[str, tuple[str, str]] = {}
    scanned_files = 0

    for label, path in LOG_SOURCES:
        if not os.path.exists(path):
            continue
        scanned_files += 1
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as f:
                if size > max_tail_bytes:
                    f.seek(size - max_tail_bytes)
                raw = f.read().decode("utf-8", errors="replace")
        except Exception:
            continue
        for line in raw.splitlines():
            if not ERROR_RE.search(line):
                continue
            sig = _normalize_sig(line)
            if not sig:
                continue
            counter[sig] += 1
            if sig not in samples:
                samples[sig] = (label, line.strip()[:160])

    lines = [
        f"# 星辉夜间自省与修复提案（{now_str}）",
        f"- 已扫描日志文件：{scanned_files} 份，发现异常模式：{len(counter)} 类（累计 {sum(counter.values())} 次）",
        "",
    ]

    if not counter:
        lines.append("✅ 近 24 小时核心日志未检出显著异常，系统稳如泰山！")
    else:
        lines.append("## Top 高频异常与建议补丁")
        for idx, (sig, cnt) in enumerate(counter.most_common(5), 1):
            src_label, sample = samples[sig]
            advice = "建议抽查堆栈上下文，固化为 regression_check.py 回归用例后修复。"
            for pat, tip in SUGGESTIONS:
                if pat.search(sample):
                    advice = tip
                    break
            lines.append(f"{idx}. **[{src_label}] 出现 {cnt} 次**：`{sample}`")
            lines.append(f"   - 建议方案：{advice}")

    report = "\n".join(lines) + "\n"
    os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
    tmp = REPORT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(report)
    os.replace(tmp, REPORT_PATH)
    return report


if __name__ == "__main__":
    print(run_self_evolve())
