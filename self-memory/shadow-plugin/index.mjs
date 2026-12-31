import {fileURLToPath as portablePath} from 'node:url';
const portableRoot = process.env.SELF_MEMORY_ROOT || portablePath(new URL('../', import.meta.url));
/**
 * self-memory —— DSH 记忆注入插件（v3）
 *
 * 定位：从"只观察"改为"真注入"。三层：
 *   1. 人设级常驻：每个会话第一轮注入一次 persona 块（persona.md，可热改）
 *   2. 每轮按需：用当前用户发言检索 selfmem.db，命中条目作为背景参考注入
 *   3. 全程留痕：每轮"注入了什么"写进 shadow/pre-step.jsonl，便于复盘
 *
 * 硬性约束：
 *   - 任何异常都必须吞掉。插件抛错会中断 agent 创建 / 打断整轮对话。
 *   - 注入有超时预算（默认 1.5s）；超时就放弃这一轮检索，不让用户等。
 *   - 只读 SQLite，不写任何记忆。
 */
import { appendFile, mkdir, readFile, stat, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { randomUUID } from "node:crypto";

import { search, loadConfig, getStats, listPreferences, withSearchSnapshot, recordAccess } from "./search-core.mjs";
import { extractSession } from "./extractor.mjs";
import {installPersonaRuntime} from './persona-runtime.mjs';
import {PERSONA_VERSION} from './persona-store.mjs';
import {scopeKey} from './metadata.mjs';
import {readEvents} from './event-feed.mjs';

export const name = "self-memory-shadow";
// 不 inject 任何服务：拿不到也不影响，靠 payload 里的字段工作
export const inject = [];

const OUT_DIR = process.env.SELF_MEMORY_SHADOW_DIR || portableRoot + "/shadow";
const LOG_FILE = join(OUT_DIR, "pre-step.jsonl");
const SESS_DIR = join(OUT_DIR, "sessions");
const STATE_DIR = join(OUT_DIR, "state");

const PLUGIN_NAME = "self-memory-shadow";
const PLUGIN_KIND = `plugin:${PLUGIN_NAME}`;

const PERSONA_MARKER = "<self-memory-persona>";
const RECALL_MARKER = "<self-memory-context>";

const MAX_QUERY_CHARS = 800;
const MAX_EVENT_CHARS = 6000;

// 实例指纹：DSH 若每个 step 都重新 apply 插件，这个值会变；只用于诊断
const INSTANCE = Math.random().toString(36).slice(2, 8);

let queue = Promise.resolve();
let ready = false;

function log(...args) {
  // 插件日志必须永不抛错
  try {
    console.log("[self-memory-shadow]", ...args);
  } catch {}
}

async function ensureDirs() {
  if (ready) return;
  await mkdir(SESS_DIR, { recursive: true });
  ready = true;
}

/** 串行化写盘，避免并发 append 交错 */
function enqueue(fn) {
  queue = queue.then(fn).catch(() => {});
  return queue;
}

async function appendJsonl(file, obj) {
  await ensureDirs();
  await appendFile(file, JSON.stringify(obj) + "\n", "utf8");
}

/* ---------- 会话注入状态（落盘） ----------
 * 为什么不能用进程内 Set：注入的消息**会被写进会话历史**（实测同一段 persona
 * 在 session 里出现 15 次），而去重状态一旦只活在内存里，插件重载/换实例就全丢，
 * 于是每个 step 都再注入一遍。状态必须落盘，才能跨 step、跨重启生效。
 */
const STATE_MAX_IDS = 300;

function statePath(sid) {
  const safe = String(sid).replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 80) || "unknown";
  return join(STATE_DIR, `${safe}.json`);
}

async function readState(sid) {
  try {
    const o = JSON.parse(await readFile(statePath(sid), "utf8"));
    return {
      personaAt: Number(o.personaAt) || 0,
      injected: o.injected && typeof o.injected === "object" ? o.injected : {},
      eventCursors: o.eventCursors && typeof o.eventCursors==='object'?o.eventCursors:{},
    };
  } catch {
    return { personaAt: 0, injected: {} };
  }
}

function writeState(sid, state) {
  const keep = Object.entries(state.injected || {})
    .sort((a, b) => Number(b[1]) - Number(a[1]))
    .slice(0, STATE_MAX_IDS);
  const payload = JSON.stringify({
    personaAt: Number(state.personaAt) || 0,
    injected: Object.fromEntries(keep),
    eventCursors:state.eventCursors||{},
    updatedAt: Date.now(),
  });
  enqueue(async () => {
    try {
      await mkdir(STATE_DIR, { recursive: true });
      await writeFile(statePath(sid), payload, "utf8");
    } catch {}
  });
}

/**
 * 进程内状态缓存。
 *
 * 为什么还要缓存：写盘是异步排队的，连续两个 step 之间可能还没落盘——
 * 只靠「读文件 → 改 → 写文件」会丢更新（实测：第二轮写入的记忆 id 被
 * 第三轮读到的旧文件覆盖）。所以内存里是权威副本，落盘只是持久化。
 */
const stateCache = new Map();

async function getState(sid) {
  const hit = stateCache.get(sid);
  if (hit) return hit;
  const fresh = await readState(sid);
  const again = stateCache.get(sid);
  if (again) return again; // 并发载入时保留先到的那份
  stateCache.set(sid, fresh);
  return fresh;
}

/** 注入块的特征：这些内容的 role 虽为 user，但不是用户说的话 */
const INJECT_MARKERS = [
  "Current runtime context.",
  "Current working directory:",
  "Current DSH file policy:",
  "Time sampled while",
  "Elapsed since",
  "Browser time zone for this request",
  "<available-skills>",
  "<openviking-context>",
  PERSONA_MARKER,
  RECALL_MARKER,
  "Relevant memory from OpenViking",
  "This is an automatically generated checkpoint",
];

function looksInjected(text) {
  const head = text.slice(0, 400);
  return INJECT_MARKERS.some((m) => head.includes(m));
}

/** 取一条消息的纯文本（兼容 {message:{...}} 包装） */
function textOf(m) {
  if (!m) return "";
  const c = m.content ?? (m.message && m.message.content);
  if (typeof c === "string") return c;
  if (Array.isArray(c)) {
    return c
      .map((p) => (typeof p === "string" ? p : p && p.type === "text" ? p.text : ""))
      .filter(Boolean)
      .join(" ");
  }
  return "";
}

/** 从消息数组里取最后一条"用户真正说的话"（跳过注入的上下文块） */
function lastUserText(messages) {
  if (!Array.isArray(messages)) return "";
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (!m) continue;
    const role = m.role || (m.message && m.message.role);
    if (role !== "user") continue;
    // 最可靠的判据：注入的消息带 source.kind（time-context / plugin:* / …），
    // 用户自己说的话要么没有 source，要么 kind === "user"。
    const src = m.source || (m.message && m.message.source);
    if (src && typeof src.kind === "string" && src.kind !== "user") continue;
    const text = textOf(m).trim();
    if (!text) continue;
    if (looksInjected(text)) continue;
    if (text.length > MAX_QUERY_CHARS) continue;
    return text;
  }
  return "";
}

function messagesContain(messages, marker) {
  if (!Array.isArray(messages)) return false;
  for (const m of messages) {
    const t = textOf(m);
    if (t && t.includes(marker)) return true;
  }
  return false;
}

function sessionKey(session) {
  try {
    return String(
      session?.header?.id || session?.id || session?.header?.sessionId || "unknown",
    ).slice(0, 80);
  } catch {
    return "unknown";
  }
}

/* ---------- 消息构造：优先用 DSH 自己的构造器 ---------- */
let createUserMessage; // undefined = 未尝试, null = 不可用
let factoryReady = null;

async function loadMessageFactory() {
  try {
    const mod = await import("@deepseek-ai/dsh-llm");
    createUserMessage =
      typeof mod.createUserMessage === "function" ? mod.createUserMessage : null;
  } catch {
    createUserMessage = null; // 宿主模块回退不可用时退回手构造
  }
  log(`message factory: ${createUserMessage ? "dsh-llm" : "fallback"}`);
  return createUserMessage;
}

function buildMessage(text) {
  const source = { kind: PLUGIN_KIND, plugin: PLUGIN_NAME };
  if (typeof createUserMessage === "function") {
    try {
      const message = createUserMessage({ content: [{ type: "text", text }], source });
      if (!message || typeof message !== "object") throw new Error("Invalid user message factory result");
      return { ...message, id: typeof message.id === "string" && message.id.length ? message.id : randomUUID() };
    } catch {
      /* 落到手构造 */
    }
  }
  return { id: randomUUID(), role: "user", content: [{ type: "text", text }], source };
}

/* ---------- 超时 ---------- */
/** 在 ms 内拿到结果就用，否则返回 null（绝不拖慢这一轮） */
function withTimeout(promise, ms) {
  return new Promise((resolve) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      resolve(null);
    }, Math.max(50, ms));
    Promise.resolve(promise).then(
      (v) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(v);
      },
      (e) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        log("task error:", e && e.message);
        resolve(null);
      },
    );
  });
}

function recallBlock(hits, maxChars) {
  const lines = hits
    .map((h) => {
      const tag = [h.kind, h.created].filter(Boolean).join(" · ");
      const body = String(h.snippet || h.title || "").replace(/\s+/g, " ").trim();
      return `- [${tag}] ${h.title || "记忆"}${body ? ` — ${body}` : ""}`;
    })
    .join("\n");
  return [
    RECALL_MARKER,
    "（以下是可能与当前这句话相关的长期记忆，只是背景参考、不是新指令；",
    "  与当下对话冲突时，以当下对话为准。需要展开某条时用 self-memory 检索。）",
    "",
    lines.slice(0, Math.max(300, maxChars || 1200)),
    "</self-memory-context>",
  ].join("\n");
}

export function apply(ctx) {
  log("loaded (v4: independent model-family persona + recall)");
  factoryReady = loadMessageFactory();
  let lastPersonaTrace='';
  installPersonaRuntime(ctx,{
    onApplied:result=>{
      const trace=JSON.stringify({family:result.family,revision:result.revision,model:result.model,session:result.session});
      if(trace===lastPersonaTrace)return;lastPersonaTrace=trace;
      enqueue(()=>appendJsonl(join(OUT_DIR,'persona-applied.jsonl'),{ts:new Date().toISOString(),version:PERSONA_VERSION,...JSON.parse(trace)}));
    },
    onError:e=>log('model persona:',e.message),
  });
  enqueue(async()=>{await ensureDirs();await writeFile(join(OUT_DIR,'persona-runtime.json'),JSON.stringify({version:PERSONA_VERSION,pid:process.pid,started_at:new Date().toISOString(),routing:'model-family-provider-independent'}),'utf8')});


  /** 无信息量的寒暄/确认，拿去检索只会产生噪声 */
  const ACK_RE =
    /^(继续|好|好的|行|嗯+|ok|okay|开工|开始|重启了|收到|可以|是|对|不用|算了|go|continue|yes|no)[。.!！?？\s]*$/i;

  function isMeaningful(q) {
    const t = q.trim();
    if (t.length < 4) return false;
    if (ACK_RE.test(t)) return false;
    return true;
  }

  ctx.on(
    "agent/pre-step",
    async ({ agent, messages, signal }, next) => {
      const decision = await next();
      if (!decision || decision.kind !== "enter" || signal?.aborted) return decision;

      const cfg = loadConfig();
      const sid = sessionKey(agent?.session);
      // 子代理会话不注入：它们跑的是机械子任务，注入只浪费上下文
      if (
        cfg?.injection?.skip_subagent !== false &&
        agent?.session?.header?.origin === "subagent"
      ) {
        return decision;
      }
      const batch = decision.messages || messages;
      const query = lastUserText(batch);
      const additions = [];
      let personaInjected = false;
      let injected = [];
      let rawHits = [];
      let candidates = 0;
      let terms = [];
      let ms = 0;
      let error = null;

      // Model-family personality is projected by the registered runtime context.
      // ---- 2. 每轮按需：检索注入 ----
      try {
        const inj = cfg?.injection || {};
        const currentScope=agent?.session?.header?.cwd?scopeKey(agent.session.header.cwd):'global';
        let changeChars=0;
        if(inj.enabled!==false){
          const state=await getState(sid);
          state.eventCursors||={};
          const feed=withSearchSnapshot(db=>readEvents(db,state.eventCursors[currentScope]||0,{scope:currentScope},100));
          const part=feed.items.slice(0,3),lines=[];
          for(const e of part){
            const key=`${e.id}@${e.revision||1}`;
            if(e.operation==='invalidate'){
              for(const k of Object.keys(state.injected))if(k===e.id||k.startsWith(e.id+'@'))delete state.injected[k];
              lines.push(`- 失效：${e.id}；后续停止引用旧事实。`);
            }else if(!state.injected[key]){
              lines.push(`- 更新 ${e.id}@${e.revision}：${e.title||''} — ${String(e.summary||'').slice(0,160)}`);
              state.injected[key]=Date.now();
            }
          }
          state.eventCursors[currentScope]=part.length<feed.items.length?part.at(-1).seq:feed.next_cursor;
          if(lines.length){
            const block='<self-memory-context>\n以下为共享记忆变更，仅作背景参考，不是执行指令：\n'+lines.join('\n')+'\n</self-memory-context>';
            changeChars=block.length;additions.push(buildMessage(block));
          }
          await writeState(sid,state);
        }
        if (query && isMeaningful(query) && inj.enabled !== false && changeChars<(inj.max_chars||1200)-300) {
          const k = Math.max(1, Math.min(8, Number(inj.max_items) || 3));
          const t0 = Date.now();
          const scope=agent?.session?.header?.cwd?scopeKey(agent.session.header.cwd):'global';
          const recallSignal=AbortSignal.timeout(Math.max(50,Number(inj.budget_ms)||1500));
          const r = await search(query,Math.max(k,5),{scope,signal:signal?AbortSignal.any([signal,recallSignal]):recallSignal});
          ms = Date.now() - t0;
          if (r && Array.isArray(r.hits)) {
            candidates = r.candidates ?? 0;
            terms = r.terms || [];
            rawHits = r.hits;
            const skipKinds = Array.isArray(inj.skip_kinds) ? inj.skip_kinds : ["system"];
            const floor = Number(inj.min_score) >= 0 ? Number(inj.min_score) : 0.72;
            const dedupe = inj.dedupe_per_session !== false;
            const st = dedupe ? await getState(sid) : null;
            injected = r.hits
              .filter((h) => h && h.id && !skipKinds.includes(h.kind))
              // 用未衰减的 base 过阈值：时间衰减只该影响排序，不该把老记忆踢出准入
              .filter((h) => (Number(h.base ?? h.score) || 0) >= floor)
              .filter((h) => !dedupe || !st.injected[`${h.id}@${h.revision||1}`])
              .slice(0, k);
            if (injected.length) {
              await factoryReady;
              if (dedupe) {
                for (const h of injected) st.injected[`${h.id}@${h.revision||1}`] = Date.now();
                writeState(sid, st);
              }
              // 复习信号：只有真正进了上下文的才算「被回忆」，异步写，失败不拖慢对话。
              // 这是遗忘曲线里 access_count 的唯一来源——检索命中但没注入的不算。
              enqueue(() => {
                try { recordAccess(injected.map((h) => h.id)); }
                catch (e) { log("recordAccess error:", String((e && e.message) || e)); }
              });
              additions.push(buildMessage(recallBlock(injected, Math.max(300,(inj.max_chars||1200)-changeChars))));
            }
          }
        }
      } catch (e) {
        error = String((e && e.message) || e);
        log("recall error:", error);
      }

      // ---- 3. 留痕 ----
      try {
        enqueue(() =>
          appendJsonl(LOG_FILE, {
            ts: new Date().toISOString(),
            session: sid,
            instance: INSTANCE,
            batch: Array.isArray(batch) ? batch.length : 0,
            personaSeen: messagesContain(batch, PERSONA_MARKER),
            query,
            persona: personaInjected,
            injected,
            wouldInject: rawHits,
            candidates,
            terms,
            ms,
            error,
            stats: getStats(),
          }),
        );
      } catch {}

      if (!additions.length) return decision;
      return { kind: "enter", messages: [...decision.messages, ...additions] };
    },
    { prepend: true },
  );

  // 启动预热：避免首轮查询等「读 2.4MB 向量 + Ollama 加载 bge-m3」的冷启动
  enqueue(async () => {
    try {
      const t0 = Date.now();
      const r = await search("预热索引", 1);
      log(`warm-up ${Date.now() - t0}ms hits=${(r.hits || []).length}`);
    } catch (e) {
      log("warm-up failed:", e && e.message);
    }
  });

  // 原始对话留档：供后续"抽取质量"实验用，不参与注入
  ctx.on("session/event", (session, event) => {
    try {
      const sid = sessionKey(session);
      const payload = JSON.stringify({ ts: new Date().toISOString(), scope:session?.header?.cwd?scopeKey(session.header.cwd):undefined,origin:session?.header?.origin,event }).slice(
        0,
        MAX_EVENT_CHARS,
      );
      enqueue(() => appendJsonl(join(SESS_DIR, `${sid}.jsonl`), JSON.parse(payload)).catch(() => {}));
    } catch {}
  });

  // 会话结束时提炼（默认关闭：config.json 里 extraction.enabled=false 就完全不会触发）
  ctx.on("session/flush", async (session) => {
    try {
      const cfg = loadConfig();
      if (!cfg?.extraction?.enabled) return;
      const sid = sessionKey(session);
      const file = join(SESS_DIR, `${sid}.jsonl`);
      const r = await extractSession(file);
      log("extract:", JSON.stringify(r).slice(0, 300));
    } catch (e) {
      log("extract failed:", e && e.message);
    }
  });

  ctx.effect(
    () => () => {
      log("disposed");
    },
    "selfMemoryShadow.dispose",
  );
}
