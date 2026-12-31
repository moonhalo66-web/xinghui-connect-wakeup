import {fileURLToPath as portablePath} from 'node:url';
const portableRoot = process.env.SELF_MEMORY_ROOT || portablePath(new URL('../', import.meta.url));
/**
 * self-memory 提炼器（成本受控）
 *
 * 设计原则：宁可不提炼，也不乱花钱。
 *   1. 默认 enabled=false、dry_run=true —— 不显式开启就不会有 LLM 调用
 *   2. 攒批：只有会话里积累到 min_turns 轮才提炼一次，而不是每轮一次
 *   3. 压缩输入：只取 user + assistant 文本，丢掉工具返回，硬截断到 max_input_chars
 *   4. 先检索再提炼：把已有相似记忆的摘要一起喂进去，让模型输出 ADD/UPDATE/SKIP，
 *      避免同一件事被反复写入
 *   5. 预算护栏：daily_token_budget 用完当天不再调用
 *   6. 全部计量：每次调用的估算 token 与耗时落到 stats.json，随时可对账
 */
import { readFileSync, statSync, writeFileSync } from "node:fs";
import { appendFile } from "node:fs/promises";
import { join } from "node:path";

import { loadConfig, search } from "./search-core.mjs";
import { filterTurns, postFilter } from "./salience.mjs";

const PLUGIN_DIR = portableRoot + "/shadow-plugin";
const SESS_DIR = portableRoot + "/shadow/sessions";
const OUT_DIR = portableRoot + "/shadow";
const USAGE_PATH = join(OUT_DIR, "extract-usage.jsonl");
const PROMPT_DIR = join(OUT_DIR, "prompts");
/** 所有"选择不记"的决定都落这里，便于审计 */
const JOIN_NOTREMEMBERED = join(OUT_DIR, "not-remembered.jsonl");

/** 粗略 token 估算：中文约 1 字 ≈ 0.6 token，英文约 4 字符 ≈ 1 token。
 *  只用于预算护栏与对账，不是精确计费口径。 */
export function estimateTokens(text) {
  const s = String(text || "");
  const cjk = (s.match(/[\u4e00-\u9fff]/g) || []).length;
  const rest = s.length - cjk;
  return Math.ceil(cjk * 0.6 + rest / 4);
}

/** 注入块识别：记忆上下文、运行时快照、检查点摘要 —— 都不是用户发言 */
const INJECTED_MARKERS = [
  "Current runtime context.",
  "<openviking-context",
  "Relevant memory from OpenViking",
  "This is an automatically generated checkpoint",
  "<available-skills>",
  "<system-reminder>",
];

function INJECTED(text) {
  const head = String(text).slice(0, 400);
  return INJECTED_MARKERS.some((m) => head.includes(m));
}

/**
 * 从会话留档抽出"真实用户发言"。
 *
 * 权威区分是 `user/message` 事件的 `source.kind`：
 *   "user"                          → 真实用户发言   ✅ 只保留这个
 *   "plugin:openviking-memory"      → 注入的记忆上下文
 *   "tool-jobs"                     → 后台任务通知
 *   "runtime-context"/"time-context"→ 运行时快照
 *
 * 早期会话可能没有 user/message，退回 agent/inbox/spliced 并用文本特征兜底。
 */
export function readTurns(sessionFile) {
  const lines = readFileSync(sessionFile, "utf8").split("\n").filter(Boolean);
  const turns = [];
  const seen = new Set();
  const norm = (s) => s.replace(/[\s，。,.!！?？、；;：:]/g, "");

  const pushText = (raw) => {
    const t = String(raw || "").trim();
    if (!t) return;
    if (INJECTED(t)) return;
    const key = norm(t);
    if (!key || seen.has(key)) return;
    seen.add(key);
    turns.push({ role: "user", text: t });
  };

  const textOf = (c) =>
    Array.isArray(c)
      ? c.filter((p) => p && p.type === "text").map((p) => p.text).join("\n")
      : typeof c === "string" ? c : "";

  let sawUserMessage = false;

  for (const line of lines) {
    let d;
    try {
      d = JSON.parse(line);
    } catch {
      continue;
    }
    const ev = d.event || {};
    const data = ev.data || {};

    // ① 首选：user/message + source.kind === "user"
    if (ev.type === "user/message") {
      sawUserMessage = true;
      const src = data.source || {};
      const kind = typeof src === "string" ? src : src.kind;
      if (kind !== "user") continue; // 注入块一律排除
      pushText(textOf(data.content));
    }
  }

  // ② 兜底：老会话没有 user/message，只能从 spliced 里挑
  if (!sawUserMessage) {
    for (const line of lines) {
      let d;
      try {
        d = JSON.parse(line);
      } catch {
        continue;
      }
      const ev = d.event || {};
      const data = ev.data || {};
      if (ev.type !== "agent/inbox/spliced" || !Array.isArray(data.inserted)) continue;
      for (const msg of data.inserted) {
        const src = (msg && msg.source) || {};
        const kind = typeof src === "string" ? src : src.kind || "";
        if (kind && kind !== "user") continue;
        pushText(textOf(msg && msg.content));
      }
    }
  }

  return turns;
}

/**
 * 读会话里助手的正文（只认 assistant/message，不认 tool/result）。
 * 用途：给提炼提供"这句话的答复是什么"的上下文 —— 只作解释，不作为用户偏好证据。
 */
export function readAssistantTexts(sessionFile) {
  const lines = readFileSync(sessionFile, "utf8").split("\n").filter(Boolean);
  const out = [];
  for (const line of lines) {
    let d;
    try {
      d = JSON.parse(line);
    } catch {
      continue;
    }
    const ev = d.event || {};
    if (ev.type !== "assistant/message") continue;
    const data = ev.data || {};
    const msg = data.message || {};
    const c = msg.content;
    const text = Array.isArray(c)
      ? c.filter((p) => p && p.type === "text").map((p) => p.text).join("\n")
      : typeof c === "string" ? c : "";
    const t = String(text || "").trim();
    if (t.length > 40) out.push(t);
  }
  return out;
}

const SYS_PROMPT = `你是记忆提炼器。任务不是"尽量多记"，而是"只记值得长期留用的"。
只输出 json：{"ops":[...]}，不要任何解释。（必须是合法 json 文本，不要 markdown 代码块）

每个 op 形如：
{"op":"ADD","kind":"events|preferences|entities","title":"不超过20字","summary":"一句话事实(<=80字)","body":"markdown要点","tags":["..."],"importance":1-5}
{"op":"UPDATE","target":"已有记忆的 id","summary":"修订后的事实","importance":1-5}
{"op":"SKIP","reason":"为什么这条不值得记"}

## 必须记（importance 4-5）
- 用户做出的**决定与选择**：选了哪个方案、不用哪个、定成什么样
- 用户的**偏好与禁忌**：喜欢/反感什么、绝不接受什么
- 长期**约定与边界**：以后都按什么来、哪些东西不许碰
- **踩过的坑与结论**：因为什么导致失败、以后怎么避开
- **可复用的具体事实**：端口、路径、版本、配置项、命名规则、接口约定

## 不要记（一律 SKIP）
- 寒暄、确认、催促："继续""好的""开工""重启了""谢谢"
- **过程性叙述**："我刚看了文件""我发现""正在跑""接下来我"
- 临时状态："稍等""在跑测试""还没完成"
- **可以从代码或文件直接读到的内容**：函数名、代码片段、目录结构、文件清单
- 一次性的中间步骤与试错过程（除非结论有复用价值）
- 与"已有记忆"语义重复的内容 —— 重复就 SKIP，只有**事实发生变化**才 UPDATE
- 你拿不准是否值得记的 —— **一律 SKIP**（宁可漏记，不要污染记忆库）

## importance 打分
5 = 长期约束或核心偏好（几个月后仍然有效）
4 = 明确决定或关键结论
3 = 一般事实，可能有用
2 = 边缘信息
1 = 几乎无用

## 硬性要求
- 一条 op 只讲一件事。
- ADD 的 title 不超过 20 字，summary 不超过 80 字。
- **保留否定与条件**：用户说"不是必须 X""别用 Y""如果…才…"时，事实必须写成否定/条件形式，
  不得反写成肯定句；允许 ≠ 禁止，建议 ≠ 决定，可选 ≠ 必须。
- **保留说话人与状态**：不得把助手的话写成用户的决定；助手提出但用户未确认的建议一律 SKIP。
- 不要替用户推测他没说过的偏好。
- 如果整段对话都不值得记，就只输出一条 {"op":"SKIP","reason":"..."}。`;

export function buildPrompt(userTurns, assistantTexts, existingHits, cfg) {
  const maxChars = cfg.extraction.max_input_chars;

  let convo = "";
  for (const t of userTurns) convo += `[用户] ${t.text}\n`;
  for (const a of assistantTexts.slice(-3)) convo += `[助手] ${a}\n`;
  if (convo.length > maxChars) convo = convo.slice(0, maxChars) + "\n…（已截断）";

  const existing = (existingHits || [])
    .slice(0, cfg.extraction.dedupe_top)
    .map((h) => `- id=${h.id}｜${h.title}｜${h.snippet}`)
    .join("\n") || "（无相近记忆）";

  const user = `## 已有相近记忆（用于去重）\n${existing}\n\n## 本轮对话\n${convo}`;
  return { system: SYS_PROMPT, user };
}

/** 从环境变量或 ov.conf 取 DeepSeek key（不打印） */
function resolveApiKey(cfg) {
  const envKey = process.env[cfg.extraction.api_key_env || "DEEPSEEK_API_KEY"];
  if (envKey) return { key: envKey, source: "env" };
  try {
    const conf = JSON.parse(readFileSync(join(process.env.USERPROFILE || "", ".openviking", "ov.conf"), "utf8"));
    const k = conf && conf.vlm && conf.vlm.api_key;
    if (k) return { key: k, source: "ov.conf" };
  } catch {}
  return { key: "", source: "none" };
}

/**
 * 调模型。两种后端：
 *   provider=ollama  本地模型（免费、不联网）
 *   provider=openai  OpenAI 兼容（DeepSeek 等，按 token 计费）
 */
/**
 * 给 Ollama 的 JSON Schema —— 小模型经常忘记包一层 {"ops":[...]}，
 * 用结构化输出（structured outputs）从解码层面强制格式，比"请输出 JSON"可靠得多。
 */
const OPS_SCHEMA = {
  type: "object",
  properties: {
    ops: {
      type: "array",
      items: {
        type: "object",
        properties: {
          op: { type: "string", enum: ["ADD", "UPDATE", "SKIP"] },
          kind: { type: "string", enum: ["events", "preferences", "entities"] },
          title: { type: "string" },
          summary: { type: "string" },
          body: { type: "string" },
          importance: { type: "integer" },
          tags: { type: "array", items: { type: "string" } },
          reason: { type: "string" },
          target: { type: "string" },
        },
        required: ["op"],
      },
    },
  },
  required: ["ops"],
};

/** 容错解析：{"ops":[...]} / {"op":...} 单对象 / 裸数组，都归一成数组 */
export function normalizeOps(content) {
  let parsed = null;
  try {
    parsed = JSON.parse(content);
  } catch {
    const m = String(content || "").match(/[[{][\s\S]*[\]}]/);
    if (m) {
      try {
        parsed = JSON.parse(m[0]);
      } catch {
        return [];
      }
    } else {
      return [];
    }
  }
  if (Array.isArray(parsed)) return parsed;
  if (parsed && Array.isArray(parsed.ops)) return parsed.ops;
  if (parsed && typeof parsed === "object" && (parsed.op || parsed.kind)) return [parsed];
  return [];
}

export async function callLLM(prompt, cfg) {
  const E = cfg.extraction || {};
  const provider = String(E.provider || "openai").toLowerCase();
  const model = E.model || (provider === "ollama" ? "qwen2.5:3b" : "deepseek-flash");

  // ── 本地：Ollama 原生 /api/chat，format=json 强制结构化输出 ──
  if (provider === "ollama") {
    const base = (E.ollama_base || "http://127.0.0.1:11434").replace(/\/+$/, "");
    const t0 = Date.now();
    let res;
    try {
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), E.timeout_ms || 120000);
      try {
        res = await fetch(`${base}/api/chat`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            model,
            stream: false,
            // 传 schema 而不是 "json"：从解码层面强制 {"ops":[...]} 结构
            format: OPS_SCHEMA,
            options: {
              temperature: 0.2,
              num_predict: E.max_output_tokens || 900,
              num_ctx: E.num_ctx || 4096,
            },
            messages: [
              { role: "system", content: prompt.system },
              { role: "user", content: prompt.user },
            ],
          }),
          signal: ctl.signal,
        });
      } finally {
        clearTimeout(timer);
      }
    } catch (e) {
      return { error: `ollama-unreachable: ${e.message}`, ms: Date.now() - t0, provider };
    }
    const ms = Date.now() - t0;
    if (!res.ok) {
      const txt = await res.text().catch(() => "");
      return { error: `http ${res.status}`, detail: txt.slice(0, 300), ms, provider };
    }
    const data = await res.json();
    return {
      content: (data.message && data.message.content) || "",
      ms,
      provider,
      // Ollama 的计数单位是 token，可直接对账
      usage: {
        prompt_tokens: data.prompt_eval_count ?? null,
        completion_tokens: data.eval_count ?? null,
      },
      model,
      cost: 0,
    };
  }

  // ── 云端：OpenAI 兼容 ──
  const { key, source } = resolveApiKey(cfg);
  if (!key) return { error: "no-api-key", source, provider };
  const base = (E.api_base || "https://api.deepseek.com/v1").replace(/\/+$/, "");
  const body = {
    model: cfg.extraction.model || "deepseek-flash",
    messages: [
      { role: "system", content: prompt.system },
      { role: "user", content: prompt.user },
    ],
    max_tokens: cfg.extraction.max_output_tokens || 900,
    temperature: 0.2,
    response_format: { type: "json_object" },
  };
  const t0 = Date.now();
  const res = await fetch(`${base}/chat/completions`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${key}` },
    body: JSON.stringify(body),
  });
  const ms = Date.now() - t0;
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    return { error: `http ${res.status}`, detail: txt.slice(0, 300), ms, source };
  }
  const data = await res.json();
  const content = data.choices?.[0]?.message?.content || "";
  return {
    content,
    provider,
    model: body.model,
    ms,
    source,
    usage: data.usage || null,
  };
}

/** 今日已用 token（从 usage 日志累计） */
export function usedTokensToday() {
  try {
    const today = new Date().toISOString().slice(0, 10);
    const lines = readFileSync(USAGE_PATH, "utf8").split("\n").filter(Boolean);
    let sum = 0;
    for (const l of lines) {
      try {
        const d = JSON.parse(l);
        if (String(d.ts || "").startsWith(today)) sum += (d.in || 0) + (d.out || 0);
      } catch {}
    }
    return sum;
  } catch {
    return 0;
  }
}

/* ---------- 增量去重：同一会话不重复提炼同样的内容 ---------- */
const STATE_PATH = join(OUT_DIR, "extract-state.json");

function readState() {
  try {
    return JSON.parse(readFileSync(STATE_PATH, "utf8"));
  } catch {
    return {};
  }
}

function writeState(state) {
  try {
    writeFileSync(STATE_PATH, JSON.stringify(state, null, 2), "utf8");
  } catch (e) {
    console.error("[self-memory] 状态写入失败:", e.message);
  }
}

const hashTurns = (turns) => {
  let h = 0;
  const s = turns.map((t) => t.text).join("\u0000");
  for (let i = 0; i < s.length; i++) {
    h = (h * 31 + s.charCodeAt(i)) | 0;
  }
  return `${turns.length}:${h}`;
};

/** 提炼主入口。返回 { skipped: reason } 或 { ops, usage } */
export async function extractSession(sessionFile) {
  const cfg = loadConfig();
  const E = cfg.extraction;
  if (!E.enabled) return { skipped: "disabled" };

  const allTurns = readTurns(sessionFile);

  // ── 第 1 层：本地显著性预筛（零 token 成本）──
  // 只把"可能值得记"的轮次送去提炼，寒暄/过程叙述在这里就被挡掉
  const gate = E.prefilter === false
    ? { kept: allTurns, dropped: [] }
    : filterTurns(allTurns, E.salience_threshold ?? 0.45);

  if (gate.dropped.length) {
    try {
      await appendFile(
        JOIN_NOTREMEMBERED,
        gate.dropped.map((d) => JSON.stringify({
          ts: new Date().toISOString(),
          stage: "prefilter",
          text: d.text,
          score: d.score,
          why: d.why,
          session: sessionFile,
        })).join("\n") + "\n",
        "utf8",
      );
    } catch (e) {
      console.error("[self-memory] prefilter 日志写入失败:", e.message);
    }
  }

  const turns = gate.kept;
  if (turns.length < (E.min_turns || 8)) {
    return {
      skipped: `meaningful-turns<${E.min_turns}`,
      meaningful: turns.length,
      total: allTurns.length,
      dropped: gate.dropped.length,
    };
  }

  // ── 增量去重：内容没变就绝不重复提炼 ──
  // 之前 session/flush 每次都把整个会话重提一遍，导致 1088 个 prompt 只有 11 种内容，
  // 单一内容重复 285 次。这里用"已处理条数 + 内容哈希"做闸门。
  const sid = sessionFile.replace(/^.*[\\/]/, "").replace(/\.jsonl$/, "");
  const state = readState();
  const prev = state[sid] || {};
  const fingerprint = hashTurns(turns);
  if (prev.fingerprint === fingerprint) {
    return {
      skipped: "unchanged",
      meaningful: turns.length,
      fingerprint,
      lastRun: prev.ts || null,
    };
  }
  const fresh = prev.count && turns.length > prev.count ? turns.slice(prev.count) : turns;
  if (fresh.length < (E.min_turns || 8)) {
    // 内容变了但新料不够，先记住指纹，避免每次都被当成"新内容"反复处理
    state[sid] = { ...prev, fingerprint, count: turns.length, ts: new Date().toISOString() };
    writeState(state);
    return {
      skipped: `new-turns<${E.min_turns}`,
      fresh: fresh.length,
      meaningful: turns.length,
    };
  }

  const budget = E.daily_token_budget || 0;
  const used = usedTokensToday();
  if (budget && used >= budget) return { skipped: "daily-budget-exhausted", used, budget };

  const assistantTexts = readAssistantTexts(sessionFile);
  const lastUser = turns[turns.length - 1].text;
  let existingHits = [];
  try {
    const r = await search(lastUser, cfg.extraction.dedupe_top || 3);
    existingHits = r.hits || [];
  } catch {}

  const prompt = buildPrompt(fresh, assistantTexts, existingHits, cfg);
  const inEst = estimateTokens(prompt.system) + estimateTokens(prompt.user);

  const markDone = () => {
    const st = readState();
    st[sid] = { fingerprint, count: turns.length, ts: new Date().toISOString() };
    writeState(st);
  };

  // dry-run：只落盘 prompt，不花钱
  if (E.dry_run) {
    try {
      const { mkdirSync } = await import("node:fs");
      mkdirSync(PROMPT_DIR, { recursive: true });
      const f = join(PROMPT_DIR, `${new Date().toISOString().replace(/[:.]/g, "-")}.json`);
      writeFileSync(f, JSON.stringify({ prompt, inEst, turns: fresh.length }, null, 2), "utf8");
      await appendFile(USAGE_PATH, JSON.stringify({
        ts: new Date().toISOString(), mode: "dry-run", turns: fresh.length,
        in: inEst, out: 0, ms: 0, file: sessionFile,
      }) + "\n", "utf8");
      markDone();
      return { dryRun: true, inEst, promptFile: f, turns: fresh.length };
    } catch (e) {
      return { skipped: "dry-run-write-failed", detail: String(e) };
    }
  }

  const r = await callLLM(prompt, cfg);
  const outEst = estimateTokens(r.content || "");
  try {
    await appendFile(USAGE_PATH, JSON.stringify({
      ts: new Date().toISOString(), mode: "live", turns: fresh.length,
      in: r.usage?.prompt_tokens ?? inEst,
      out: r.usage?.completion_tokens ?? outEst,
      ms: r.ms || 0, model: cfg.extraction.model, error: r.error || null,
    }) + "\n", "utf8");
  } catch (e) {
    console.error("[self-memory] 用量日志写入失败:", e.message);
  }

  if (r.error) return { error: r.error, detail: r.detail };
  markDone();

  // 容错归一：兼容 {"ops":[...]} / 单个 {"op":...} / 裸数组
  const opsRaw = normalizeOps(r.content);

  // ── 第 3 层：后过滤（类型白名单 / 长度 / importance 阈值）──
  const { valid, rejected } = postFilter(opsRaw, {
    minImportance: E.min_importance ?? 3,
    maxSummary: E.max_summary ?? 120,
  });

  if (rejected.length) {
    try {
      await appendFile(
        JOIN_NOTREMEMBERED,
        rejected.map((x) => JSON.stringify({
          ts: new Date().toISOString(),
          stage: "postfilter",
          reason: x.reason,
          op: x.op,
          session: sessionFile,
        })).join("\n") + "\n",
        "utf8",
      );
    } catch (e) {
      console.error("[self-memory] postfilter 日志写入失败:", e.message);
    }
  }

  return {
    ops: valid,
    rejected: rejected.length,
    usage: r.usage,
    ms: r.ms,
    inEst,
    outEst,
  };
}

/** CLI：node extractor.mjs <sessionFile>  */
if (process.argv[1] && process.argv[1].endsWith("extractor.mjs")) {
  const file = process.argv[2];
  if (!file) {
    console.log("用法: node extractor.mjs <session.jsonl>");
    process.exit(1);
  }
  const r = await extractSession(file);
  console.log(JSON.stringify(r, null, 2).slice(0, 3000));
}