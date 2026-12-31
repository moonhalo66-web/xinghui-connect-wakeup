/**
 * 显著性筛选（salience）—— 决定"这条信息配不配被记住"
 *
 * 设计立场：宁可漏记，也不要把噪声写进库。
 * 记忆库一旦被"继续""好的""我正在看文件"这类内容填满，检索质量会直接崩。
 *
 * 三层：
 *   1. 预筛 scoreTurn()：纯本地规则，**零 token 成本**，先把明显不值得的挡掉
 *   2. 提示词约束：让模型只在白名单类型内输出，并要求给 importance 1-5
 *   3. 后过滤 postFilter()：校验类型/长度/重复度，importance < 阈值一律 SKIP
 *
 * 所有被丢弃的候选都写进 shadow/not-remembered.jsonl，可随时审计"它为什么没记"。
 */

/* ---------- 值得记的信号 ---------- */
const SIGNAL_STRONG = [
  // 决定与选择
  "决定", "确定", "选择", "就用", "改用", "换成", "定为", "采用",
  // 禁令与边界
  "不要", "不能", "禁止", "只能", "必须", "不允许", "别用",
  // 长期约定
  "以后", "今后", "每次", "一律", "统一", "固定", "默认",
  "记住", "约定", "规则", "标准", "边界",
  // 偏好
  "喜欢", "讨厌", "反感", "希望", "要求", "更愿意",
  // 结论与教训
  "因为", "原因是", "导致", "坑", "结论", "教训", "注意",
  // 任务指令：用户让你做什么，本身就是有价值的需求信息
  "帮我", "请你", "麻烦", "实现", "改成", "加上", "升级",
  "优化", "降低", "减少", "排查", "修复", "检查", "接入", "替换",
];

/* ---------- 具体事实的信号（数字、日期、版本、路径、端口、标识符） ---------- */
const FACTUAL =
  /\d{4}-\d{2}-\d{2}|[A-Za-z]:\\|\b\d{3,5}\b|\bv?\d+\.\d+(\.\d+)?\b|\d+%|[A-Za-z_]+_[A-Za-z_]+/;

/* ---------- 不值得记的模式 ---------- */
const TRIVIAL = /^(继续|好|好的|行|嗯+|ok|开工|开始|重启了|收到|可以|是|对|不用|算了|go|continue|yes|no|谢谢|感谢|不错|辛苦了|明白|知道了)[。.!！?？\s]*$/i;

/** 过程性叙述：讲"我正在做什么"，不是"什么是真的" */
const PROCEDURAL = /^(我?刚|我?先|现在|正在|稍等|我看看|让我|接下来我|我准备|然后我)/;

/** 注入块 / 工具输出：不是用户发言，永远不值得记（会话拼接会把它们塞进用户轮） */
const INJECTED = [
  /^background job\b/i,
  /Current runtime context\./,
  /<openviking-context/,
  /Relevant memory from OpenViking/,
  /<available-skills>/,
  /<system-reminder/,
  /This is an automatically generated checkpoint/,
  /^<environment_context>/,
];

export function isInjected(text) {
  const head = String(text || "").slice(0, 400);
  return INJECTED.some((re) => re.test(head));
}

/** 纯提问（没有断言） */
const PURE_QUESTION = /^[^。！？]*[？?]\s*$/;

/**
 * 给一轮用户发言打显著性分（0~1），并给出理由。
 * 分数只是"值不值得送去提炼"的闸门，最终由模型 + importance 阈值决定去留。
 */
export function scoreTurn(text) {
  const t = String(text || "").trim();
  const reasons = [];
  let score = 0;

  if (!t) return { score: 0, reasons: ["空"] };

  if (isInjected(t)) {
    return { score: 0, reasons: ["注入块/工具输出，非用户发言"] };
  }

  if (TRIVIAL.test(t)) {
    return { score: 0, reasons: ["寒暄/确认，无信息量"] };
  }

  if (t.length < 8) {
    return { score: 0.1, reasons: ["过短，信息量不足"] };
  }

  // 基准分：过了前面的粗筛，先给一个底（本地只做粗筛，细判断交给模型）
  score = 0.3;
  reasons.push("通过粗筛 +0.30");

  if (t.length >= 12) {
    score += 0.1;
    reasons.push("长度足够 +0.10");
  }

  // 价值信号
  const hits = SIGNAL_STRONG.filter((w) => t.includes(w));
  const negated = /不(要|需要|用|改|碰|动|修|记录|上传|外泄|允许)/.test(t);
  if (hits.length || negated) {
    score += 0.2;
    const label = hits.length ? hits.slice(0, 3).join("/") : "否定式约束";
    reasons.push(`含价值信号(${label}) +0.20`);
  }

  // 具体事实
  if (FACTUAL.test(t)) {
    score += 0.1;
    reasons.push("含具体事实 +0.10");
  }

  // 过程性叙述（且无价值信号）→ 大幅降权
  if (PROCEDURAL.test(t) && !hits.length && !negated) {
    score -= 0.35;
    reasons.push("过程性叙述，无结论 -0.35");
  }

  // 纯提问（且无价值信号）→ 降权
  if (PURE_QUESTION.test(t) && !hits.length && !negated) {
    score -= 0.25;
    reasons.push("纯提问，无断言 -0.25");
  }

  score = Math.max(0, Math.min(1, score));
  return { score: Number(score.toFixed(2)), reasons };
}

/**
 * 过滤一组轮次，返回保留与丢弃（丢弃的带理由，便于审计）
 */
export function filterTurns(turns, threshold = 0.45) {
  const kept = [];
  const dropped = [];
  for (const turn of turns) {
    const s = scoreTurn(turn.text);
    if (s.score >= threshold) kept.push({ ...turn, salience: s.score, why: s.reasons });
    else dropped.push({ text: turn.text.slice(0, 200), score: s.score, why: s.reasons });
  }
  return { kept, dropped };
}

/* ---------- 后过滤：模型产出的 ops 再过一道 ---------- */
export const ALLOWED_KINDS = new Set(["events", "preferences", "entities"]);

/** 不许写进库的内容类型（可从代码/文件直接读到的、一次性的） */
const LOW_VALUE_OP = [
  /^正在/, /^刚/, /^已经完成(读取|查看|打开)/, /^文件路径/, /^代码片段/,
];

export function postFilter(ops, opts = {}) {
  const minImportance = opts.minImportance ?? 3;
  const maxSummary = opts.maxSummary ?? 120;
  const valid = [];
  const rejected = [];

  const list = Array.isArray(ops) ? ops : [];
  for (const op of list) {
    const kind = String(op?.op || "").toUpperCase();

    if (kind === "SKIP") {
      rejected.push({ op, reason: op.reason || "模型判定不值得记" });
      continue;
    }
    if (kind !== "ADD" && kind !== "UPDATE") {
      rejected.push({ op, reason: `未知操作 ${kind}` });
      continue;
    }

    const memKind = String(op.kind || "").toLowerCase();
    if (kind === "ADD" && !ALLOWED_KINDS.has(memKind)) {
      rejected.push({ op, reason: `类型不在白名单: ${memKind || "(空)"}` });
      continue;
    }

    const title = String(op.title || "").trim();
    const summary = String(op.summary || "").trim();

    if (kind === "ADD") {
      if (!title) {
        rejected.push({ op, reason: "缺 title" });
        continue;
      }
      if (title.length > 40) {
        rejected.push({ op, reason: `title 过长(${title.length})` });
        continue;
      }
      if (!summary) {
        rejected.push({ op, reason: "缺 summary" });
        continue;
      }
      if (summary.length > maxSummary) {
        rejected.push({ op, reason: `summary 过长(${summary.length}>${maxSummary})` });
        continue;
      }
      if (LOW_VALUE_OP.some((re) => re.test(summary))) {
        rejected.push({ op, reason: "内容属于过程性/可读取信息" });
        continue;
      }
      const imp = Number(op.importance ?? 3);
      if (imp < minImportance) {
        rejected.push({ op, reason: `importance ${imp} < ${minImportance}` });
        continue;
      }
    }

    if (kind === "UPDATE" && !String(op.target || "").trim()) {
      rejected.push({ op, reason: "UPDATE 缺 target" });
      continue;
    }

    valid.push(op);
  }

  return { valid, rejected };
}