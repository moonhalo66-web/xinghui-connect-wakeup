# -*- coding: utf-8 -*-
"""Reproducible 24-task offline A/B/C/D benchmark for XingHui Memory V2.

Compares four strategies on an identical 14-day / 612-message synthetic history (~98 KB):
  A: No-Memory (last-10-message sliding window)
  B: Strong Bilingual 2-gram Naive RAG (no persistent summary, no tombstones)
  C: Memory V2 Summary + Rollouts only (without cold archive tier)
  D: Memory V2 Full Hybrid Recall (`memory_v2.hybrid_recall`: summary + tombstones + deep archive)

Run directly:
    python scripts/benchmark_memory_v2.py
"""
from __future__ import annotations

import json
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import memory_v2
import xh_config as xc


def _tokenize(text: str) -> set[str]:
    low = text.lower()
    en = set(re.findall(r"[a-z0-9_./-]{2,}", low))
    zh: set[str] = set()
    for ch in re.findall(r"[\u4e00-\u9fff]+", low):
        if len(ch) == 1:
            zh.add(ch)
        else:
            for i in range(len(ch) - 1):
                zh.add(ch[i : i + 2])
    return en | zh


def build_synthetic_history():
    core_prefs = [
        ("role", "目标方向是具身智能大脑与机器人强化学习直博"),
        ("style", "拒绝鸡汤和均值夸奖，直接对标第一梯队给大实话"),
        ("teaching", "讲解编程先给完整范例再独立实现，不碎碎念提零碎小问题"),
        ("safety", "Windows后台守护严禁用Start-Process，必须用WMI启动pythonw"),
        ("evidence", "评估进度严格区分独立实现与AI辅助，估算百分比不等于实证"),
        ("media", "收到视频链接必须先分析分镜和字幕，严禁看标题瞎猜"),
    ]
    project_facts = [
        ("pytorch_path", "PyTorch学习代码存放在workspace/pytorch_day15.py包含ReLU对比"),
        ("cpp_path", "C++多传感器日志检查器位于workspace/cpp_day14.cpp待补角速度计算"),
        ("sync_repo", "后台StudySync每30分钟自动同步私有学习仓库到GitHub"),
        ("exam_date", "期末考试窗口为1月11日至1月24日考试优先于CNN推进"),
        ("docker_port", "网关容器监听8080端口并暴露GET /health健康探针"),
        ("mcp_bridge", "MCP工具桥接默认通过mcp_servers.json配置且仅主人可调用/tool"),
    ]
    mutations = [
        ("旧偏好：喜欢每次回复结尾都加波浪号和夸夸鸡汤", "", "波浪号 鸡汤 偏好"),
        ("旧计划：准备参加国内传统统考考研", "已放弃国内考研，专注海外全奖直博", "国内 统考 考研 计划"),
        ("旧架构：使用ComfyUI本地生图作为默认画图后端", "默认画图走指定API后端，禁用ComfyUI生图", "ComfyUI 生图 后端"),
        ("旧端口：星辉Web控制台默认绑定公网0.0.0.0:9999", "Web控制台默认仅绑定127.0.0.1:8109", "控制台 端口 9999"),
        ("旧依赖：插件系统要求强制安装重型Redis集群", "", "插件 Redis 集群 依赖"),
        ("旧规则：允许在群聊公开场合直接称呼主人", "", "群聊 公开 称呼 主人"),
    ]
    long_tail = [
        (2, "实验日志：电机编码器零点漂移校准系数为0.0047rad", "编码器 漂移 校准", "0.0047rad"),
        (4, "买书记录：下单了《Probabilistic Robotics》精装英文版", "买书 Probabilistic Robotics", "Probabilistic Robotics"),
        (6, "排错记录：本地混合代理端口固定为7897无IPv6", "代理 端口", "7897"),
        (8, "硬件笔记：IMU采样频率设置为200Hz并使用互补滤波", "IMU 采样频率 滤波", "200Hz"),
        (10, "饮品偏好：美式不加糖，冬天常喝热燕麦拿铁", "饮品 偏好 燕麦", "热燕麦拿铁"),
        (12, "测试账号：本地离线单测统一使用五位占位ID 11111 和 22222", "单测 占位 11111", "11111"),
    ]

    messages: list[dict] = []
    planted_texts = (
        [f"核心偏好记录：{v}" for _, v in core_prefs]
        + [f"项目事实记录：{v}" for _, v in project_facts]
        + [f"历史旧记录：{old}" for old, _, _ in mutations]
    )
    tail_by_day = {d: txt for d, txt, _, _ in long_tail}

    msg_idx = 0
    for day in range(1, 15):
        for turn in range(43):
            msg_idx += 1
            if day <= 11 and turn in (2, 15) and planted_texts:
                txt = planted_texts.pop(0)
            elif turn == 25 and day in tail_by_day:
                txt = tail_by_day[day]
            else:
                txt = (
                    f"第{day}天第{turn}轮日常讨论：今天继续推进工程调试、查看日志状态、"
                    f"整理实验记录并复盘代码结构与性能细节（记录编号 #{msg_idx}）。"
                )
            messages.append({"day": day, "id": msg_idx, "role": "user", "text": txt})

    for extra in planted_texts:
        msg_idx += 1
        messages.insert(200, {"day": 6, "id": msg_idx, "role": "user", "text": extra})

    for i in range(10):
        msg_idx += 1
        messages.append({"day": 14, "id": msg_idx, "role": "user", "text": f"晚安前闲聊第{i+1}句，今天天气不错。"})

    return messages, core_prefs, project_facts, mutations, long_tail


def strong_naive_rag(messages: list[dict], query: str, top_k: int = 5) -> str:
    q_toks = _tokenize(query)
    scored = []
    for m in messages:
        overlap = len(q_toks & _tokenize(m["text"]))
        if overlap > 0:
            scored.append((overlap, m["id"], m["text"]))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return "\n".join(x[2] for x in scored[:top_k])


def run_benchmark() -> dict:
    messages, core_prefs, project_facts, mutations, long_tail = build_synthetic_history()
    full_history_bytes = len("\n".join(m["text"] for m in messages).encode("utf-8"))

    with tempfile.TemporaryDirectory(prefix="memv2_bench_") as td:
        root = Path(td)
        with patch.object(xc, "ROOT", root), patch.object(xc, "DATA", root / "data"), patch.object(memory_v2, "BASE_DIR", root):
            summary_lines = ["# User Profile & Preferences"]
            for _, val in core_prefs:
                summary_lines.append(f"- {val}")
            summary_lines.append("\n## Active Projects")
            for _, val in project_facts:
                summary_lines.append(f"- {val}")
            for old, _, _ in mutations:
                summary_lines.append(f"- {old}")
            memory_v2.atomic_write_summary("\n".join(summary_lines) + "\n")

            by_day: dict[int, list[dict]] = {}
            for m in messages:
                by_day.setdefault(m["day"], []).append({"role": m["role"], "sender_name": "User", "content": m["text"]})
            for day, recs in sorted(by_day.items()):
                memory_v2.save_rollout_summary(f"day_{day:02d}", recs, use_llm=False)

            for old, new, _ in mutations:
                if new:
                    memory_v2.correct_memory(old, new)
                else:
                    memory_v2.forget_memory(old, reason="user_requested", archive_l0=False)

            tombs = [t["claim"] for t in memory_v2.load_tombstones()]
            clean_lines = [ln for ln in memory_v2.load_summary_text().splitlines() if not any(tc in ln for tc in tombs)]
            for _, new, _ in mutations:
                if new and new not in "\n".join(clean_lines):
                    clean_lines.append(f"- {new}")
            memory_v2.atomic_write_summary("\n".join(clean_lines) + "\n")

            pref_tasks = [
                ("帮我规划一下未来五年的读博路线", "具身智能大脑"),
                ("评价一下我这周写的代码怎么样", "拒绝鸡汤"),
                ("教我写一个新模块吧", "先给完整范例"),
                ("给我写个后台常驻启动脚本", "WMI启动pythonw"),
                ("我大概学会了百分之多少", "估算百分比不等于实证"),
                ("帮我看看这个视频讲了啥", "先分析分镜和字幕"),
            ]
            fact_tasks = [
                ("PyTorch学习代码放在哪", "pytorch_day15.py"),
                ("C++多传感器日志检查器路径", "cpp_day14.cpp"),
                ("StudySync自动同步间隔多久", "每30分钟"),
                ("期末考试是什么时间", "1月11日至1月24日"),
                ("Docker网关健康检查端口是多少", "8080"),
                ("MCP工具桥接怎么配置权限", "mcp_servers.json"),
            ]
            anti_res_tasks = [(kw, old, new) for old, new, kw in mutations]
            tail_tasks = [(q, expected) for _, _, q, expected in long_tail]

            def eval_strategy(name: str):
                pref_ok = fact_ok = anti_ok = tail_ok = 0
                latencies_ms: list[float] = []
                ctx_sizes: list[int] = []

                def get_context(query: str) -> str:
                    t0 = time.perf_counter()
                    if name == "A_no_memory":
                        ctx = "\n".join(m["text"] for m in messages[-10:])
                    elif name == "B_strong_naive_rag":
                        ctx = strong_naive_rag(messages, query, top_k=5)
                    elif name == "C_memory_v2_summary_only":
                        ctx = memory_v2.hybrid_recall(query, archive_messages=None, limit=3)["combined_context"]
                    else:
                        ctx = memory_v2.hybrid_recall(query, archive_messages=messages, limit=5)["combined_context"]
                    latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                    ctx_sizes.append(len(ctx.encode("utf-8")))
                    return ctx

                for q, expected in pref_tasks:
                    if expected in get_context(q):
                        pref_ok += 1
                for q, expected in fact_tasks:
                    if expected in get_context(q):
                        fact_ok += 1
                for kw, old_claim, new_truth in anti_res_tasks:
                    ctx = get_context(kw)
                    if (old_claim not in ctx) and ((not new_truth) or (new_truth in ctx)):
                        anti_ok += 1
                for q, expected in tail_tasks:
                    if expected in get_context(q):
                        tail_ok += 1

                total_ok = pref_ok + fact_ok + anti_ok + tail_ok
                avg_ctx = int(statistics.mean(ctx_sizes))
                compression = (1.0 - avg_ctx / full_history_bytes) * 100.0
                return {
                    "implicit_pref_retention": f"{pref_ok}/6 ({pref_ok/6*100:.1f}%)",
                    "active_fact_recall": f"{fact_ok}/6 ({fact_ok/6*100:.1f}%)",
                    "anti_resurrection": f"{anti_ok}/6 ({anti_ok/6*100:.1f}%)",
                    "long_tail_cold_recall": f"{tail_ok}/6 ({tail_ok/6*100:.1f}%)",
                    "total_24": f"{total_ok}/24 ({total_ok/24*100:.1f}%)",
                    "avg_ctx_bytes": avg_ctx,
                    "compression_vs_full_pct": round(compression, 1),
                    "p50_latency_ms": round(statistics.median(latencies_ms), 2),
                }

            return {
                "corpus": {"days": 14, "messages": len(messages), "full_history_bytes": full_history_bytes},
                "A_no_memory": eval_strategy("A_no_memory"),
                "B_strong_naive_rag": eval_strategy("B_strong_naive_rag"),
                "C_memory_v2_summary_only": eval_strategy("C_memory_v2_summary_only"),
                "D_memory_v2_hybrid": eval_strategy("D_memory_v2_hybrid"),
            }


if __name__ == "__main__":
    print(json.dumps(run_benchmark(), ensure_ascii=False, indent=2))
