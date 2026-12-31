#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""规则提炼器 —— 不用模型，0 元、毫秒级、确定性。

定位：兜底层。模型没装好 / 不想花钱 / 只想记硬约束时用它。
能可靠抓的是"模板化"的内容：禁令、约定、偏好、具体技术事实、结论。
抓不了的是需要归纳、改写、跨句推理的内容 —— 那部分交给模型或助手。

用法：
    python extract_rules.py --session <会话jsonl>   # 从影子留档提炼
    python extract_rules.py --text "用户说的一整段话"  # 直接给文本
    python extract_rules.py --session ... --dry-run   # 只看不写
"""
from portable_paths import MEMORY_HOME
from queue_io import append_records
import argparse
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path

INBOX = Path(str(MEMORY_HOME / "shadow/inbox"))
OPS_FILE = INBOX / "ops.jsonl"

# ── 模态否定：命中词前面若是"不是/并非/未/没必要"，说明这条约束本身被否定了 ──
NEG_PREFIX = re.compile(r"(?:不是|并非|未必|不一定|没必要|不需要|没有|未)\s*$")
# ── 建议 / 疑问语气：不是"决定"，命中决定类模板时要跳过 ──
DOUBT = re.compile(r"建议|推荐|可以考虑|要不要|是不是|会不会|能不能|怎么样|会怎样|如何|该怎么|[?？]")


def not_negated(text, m):
    """守卫 modal：'不是必须用 Qwen' 不能记成 '必须用 Qwen'"""
    return not NEG_PREFIX.search(text[max(0, m.start() - 4):m.start()])


def not_suggestion(text, m):
    """守卫 decision：'建议以后全部改用 X' / '换成 X 会怎样？' 都不是用户的决定"""
    return not DOUBT.search(text)


# ── 决定需要"拍板"信号：'换成 X' 可能只是一次性指令，不是长期决定 ──
DECISION_CUE = re.compile(r"决定|确定|定了|最终|就按|那就|同意|拍板|敲定|采用|选定")


def decision_ok(text, m):
    """守卫 decision：既要排除建议/疑问，也要有明确的拍板措辞"""
    return not_suggestion(text, m) and bool(DECISION_CUE.search(text))


def not_abab(text, m):
    """守卫：'能不能''要不要''准不准' 是正反问，不是禁令"""
    s = m.start()
    return not (s > 0 and s + 1 < len(text) and text[s - 1] == text[s + 1])


# ── 模板：命中即产出结构化条目 ──
# (正则, kind, importance, 标题模板, summary 模板, 守卫)
# 守卫为 None 表示无需额外判断；守卫返回 False 时该条命中作废。
PATTERNS = [
    # 禁令 / 边界
    (r"不(?:要|能|准|允许|得|许)\s*([^\n，。;；]{2,40})", "preferences", 5,
     "禁止：{}", "用户要求不要{}。", not_abab),
    (r"绝对\s*不\s*([^\n，。;；]{2,40})", "preferences", 5,
     "禁止：{}", "用户强调绝对不可以{}。", None),
    # "别用代理" / "别动 D 盘"：排除 特别/告别/区别/别人/别的 等词中的"别"
    (r"(?<![特别告分区级类性个识离有差鉴派是的人])别(?!人|的)\s*([^\n，。;；]{2,40})", "preferences", 5,
     "禁止：{}", "用户要求别{}。", None),
    (r"(?:禁止|严禁)\s*([^\n，。;；]{2,40})", "preferences", 5,
     "禁止：{}", "用户明确禁止{}。", None),
    (r"除了\s*([^\n，。;；]{2,30})\s*之外?\s*都?(?:不|别)", "preferences", 5,
     "范围限定：{}", "除{}之外都不允许。", None),
    # 长期约定
    (r"以后\s*([^\n，。;；]{4,60})", "preferences", 5,
     "约定：{}", "用户约定以后{}。", not_suggestion),
    (r"每(?:次|回)\s*([^\n，。;；]{4,60})", "preferences", 4,
     "固定做法：{}", "用户要求每次{}。", not_suggestion),
    (r"统一\s*(?:用|按|走)\s*([^\n，。;；]{2,40})", "preferences", 4,
     "统一规范：{}", "要求统一采用{}。", not_suggestion),
    (r"必须\s*([^\n，。;；]{4,60})", "preferences", 5,
     "必须：{}", "用户要求必须{}。", not_negated),
    # 偏好
    (r"我(?:更)?(?:喜欢|偏好|希望)\s*([^\n，。;；]{4,60})", "preferences", 4,
     "偏好：{}", "用户喜欢{}。", None),
    (r"我(?:很|比较)?(?:讨厌|反感|不喜欢)\s*([^\n，。;；]{2,50})", "preferences", 5,
     "反感：{}", "用户反感{}。", None),
    # 决定
    (r"(?:决定|确定|就)?(?:改用|换成|改用|采用|选择)\s*([^\n，。;；]{2,50})", "events", 4,
     "选择：{}", "确定采用{}。", decision_ok),
    # 结论 / 教训
    (r"因为\s*([^\n，。;；]{4,60})[，,]\s*(?:所以)?\s*([^\n。;；]{4,60})", "events", 4,
     "因果：{}", "因为{}，所以{}。", None),
    # 技术事实
    (r"(?:端口|port)\s*(?:是|为|=|:)?\s*(\d{2,5})", "entities", 4,
     "端口：{}", "服务端口是{}。", None),
    (r"(?:路径|目录|放在|存到|位于|安装在|装在)\s*(?:是|为|：|:|=)?\s*([A-Za-z]:\\[^\s，。;；]{2,80})", "entities", 4,
     "路径：{}", "路径为{}。", None),
    (r"(?:版本|version)\s*(?:是|为|=|:)?\s*([vV]?\d+\.\d+(?:\.\d+)?)", "entities", 3,
     "版本：{}", "版本是{}。", None),
]

NOISE = re.compile(
    r"^(继续|好|好的|行|嗯+|ok|开工|开始|重启了|收到|可以|是|对|谢谢|感谢|不错|明白|知道了)[。.!！?？\s]*$",
    re.I,
)


def norm(s):
    return re.sub(r"[\s，。,.!！?？、；;：:]", "", s or "")


def clip_cap(s, n=28):
    """把捕获文本裁到第一个断句处，避免标题里塞进整句话；顺手去掉 markdown 记号"""
    s = re.split(r"[，,。;；!！?？]", s or "")[0].strip()
    s = s.replace("**", "").replace("`", "").strip()
    return s[:n]


def make_ops(text, source="rules"):
    """从一段文本里套模板，产出候选 ops（已去重）"""
    text = (text or "").strip()
    if not text or NOISE.match(text):
        return []
    ops, seen = [], set()
    spans = []  # 已接受匹配的区间，避免同一段话被两条模板重复产出

    def overlaps(a, b):
        return not (b[1] <= a[0] or b[0] >= a[1])

    for pat, kind, imp, tpl, sm_tpl, guard in PATTERNS:
        for m in re.finditer(pat, text):
            span = (m.start(), m.end())
            if any(overlaps(span, s) for s in spans):
                continue
            if guard is not None and not guard(text, m):
                continue
            groups = [g.strip() for g in m.groups() if g and g.strip()]
            if not groups:
                continue
            cap = clip_cap(groups[0])
            if len(norm(cap)) < 2:
                continue
            title = tpl.format(cap)[:40]
            sm_groups = [clip_cap(g) for g in groups]
            try:
                summary = sm_tpl.format(*sm_groups) if len(sm_groups) > 1 else sm_tpl.format(sm_groups[0])
            except (IndexError, KeyError):
                summary = sm_tpl.format(sm_groups[0])
            summary = summary[:160]
            key = norm(title)
            if key in seen:
                continue
            seen.add(key)
            spans.append(span)
            ops.append({
                "op": "ADD",
                "kind": kind,
                "title": title,
                "summary": summary,
                "body": f"- 原始表述：{m.group(0).strip()}\n- 来源：{source}",
                "importance": imp,
                "tags": ["规则提炼"],
            })
    return ops


def read_session_turns(path):
    """从影子留档里读用户轮次（跳注入块、去重）"""
    INJECT = ["Current runtime context.", "<openviking-context",
              "Relevant memory from OpenViking", "This is an automatically generated checkpoint"]
    turns, seen = [], set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line).get("event") or {}
        except Exception:
            continue
        if ev.get("type") != "agent/inbox/spliced":
            continue
        for msg in (ev.get("data") or {}).get("inserted") or []:
            c = msg.get("content")
            t = "\n".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text") \
                if isinstance(c, list) else (c if isinstance(c, str) else "")
            t = (t or "").strip()
            if not t or any(m in t[:400] for m in INJECT):
                continue
            k = norm(t)
            if not k or k in seen:
                continue
            seen.add(k)
            turns.append(t)
    return turns


def append_ops(ops, dry_run=False):
    if not ops:
        return 0
    if dry_run:
        return len(ops)
    append_records(OPS_FILE,[{"ts":date.today().isoformat(),"source":"rules","op":op} for op in ops])
    return len(ops)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", help="影子会话 jsonl 路径")
    ap.add_argument("--text", help="直接给一段文本")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.text:
        texts = [args.text]
    elif args.session:
        texts = read_session_turns(args.session)
    else:
        print("需要 --session 或 --text")
        return 1

    all_ops = []
    for t in texts:
        ops = make_ops(t)
        if ops:
            print(f"\n输入：{t[:60]}")
            for o in ops:
                print(f"  → [{o['kind']} imp={o['importance']}] {o['title']}")
                print(f"     {o['summary']}")
        all_ops.extend(ops)

    # 批内去重（标题相同只留一条）
    uniq, seen = [], set()
    for o in all_ops:
        k = norm(o["title"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(o)

    n = append_ops(uniq, args.dry_run)
    print(f"\n{'[dry-run] ' if args.dry_run else ''}产出 {n} 条 → "
          f"{'（未写入）' if args.dry_run else OPS_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())