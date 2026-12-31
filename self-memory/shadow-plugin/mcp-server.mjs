import {fileURLToPath as portablePath} from 'node:url';
const portableRoot = process.env.SELF_MEMORY_ROOT || portablePath(new URL('../', import.meta.url));
/**
 * self-memory MCP 服务（stdio 传输）—— 让任何支持 MCP 的 AI 客户端直接接入
 *
 * 协议：JSON-RPC 2.0，逐行 JSON（MCP stdio 传输）
 * 日志一律走 stderr，stdout 只输出协议消息（否则会污染协议流）
 *
 * 暴露的工具：
 *   memory_search   { query, k?, kind? }
 *   memory_read     { id }
 *   memory_remember { kind, title, summary, body?, importance?, tags? }
 *   memory_stats    {}
 *   memory_export_index {}   （返回导出目录里的 INDEX.md 路径与摘要）
 *
 * 客户端配置示例（Claude Desktop / Cursor）：
 * {
 *   "mcpServers": {
 *     "self-memory": {
 *       "command": "node",
 *       "args": ["./self-memory/shadow-plugin/mcp-server.mjs"]
 *     }
 *   }
 * }
 */
import { appendFile, mkdir, readFile } from "node:fs/promises";
import { DatabaseSync } from "node:sqlite";
import { join } from "node:path";
import { randomUUID } from "node:crypto";
import { appendInbox } from "./queue-client.mjs";
import { normalizeMetadata } from "./metadata.mjs";
import { createInterface } from "node:readline";

import { DB_PATH, search, getStats, loadConfig } from "./search-core.mjs";
import {resolvePersona} from './persona-store.mjs';
import { postFilter } from "./salience.mjs";

const SERVER_INFO = { name: "self-memory", version: "0.1.0" };
const PROTOCOL = "2024-11-05";
const ROOT=process.env.SELF_MEMORY_ROOT||portableRoot;
const INBOX_DIR=join(ROOT,"shadow","inbox");
const INBOX_FILE = join(INBOX_DIR,"ops.jsonl");
const EXPORT_INDEX=join(ROOT,"export","INDEX.md");

const warn = (...a) => console.error("[self-memory-mcp]", ...a);

/* ---------------- 工具定义 ---------------- */
const TOOLS = [
  {name:'memory_changes',description:'读取该会话尚未接收的记忆更新；保存/使用后用 memory_ack_changes 确认。consumer 应在会话内稳定且唯一。',inputSchema:{type:'object',properties:{consumer:{type:'string'},scope:{type:'string'},include_global:{type:'boolean'},public_only:{type:'boolean'},include_unknown:{type:'boolean'}},required:['consumer']}},
  {name:'memory_ack_changes',description:'确认记忆事件已由本会话接收，cursor 使用 memory_changes 返回的 next_cursor，订阅参数保持一致。',inputSchema:{type:'object',properties:{consumer:{type:'string'},cursor:{type:'integer'},scope:{type:'string'},include_global:{type:'boolean'},public_only:{type:'boolean'},include_unknown:{type:'boolean'}},required:['consumer','cursor']}},
  {name:'memory_operation_status',description:'按 op_id 查询准确写入回执；pending 不代表已保存。',inputSchema:{type:'object',properties:{op_id:{type:'string'}},required:['op_id']}},
  {name:'memory_persona',description:'读取当前模型家族的独立性格设定；DeepSeek、Qwen等不区分供应商。新对话用实际模型名核对，不把其他AI的性格当作自己的。',inputSchema:{type:'object',properties:{ai_id:{type:'string'},model:{type:'string'}},anyOf:[{required:['ai_id']},{required:['model']}] }},
  {name:'memory_update',description:'纠正一条记忆，保留旧版本并同步向量；必须先读取当前 revision。',inputSchema:{type:'object',properties:{id:{type:'string'},expected_revision:{type:'integer'},title:{type:'string'},summary:{type:'string'},body:{type:'string'},scope:{type:'string'},memory_layer:{type:'string',enum:['core','project','temporary']},expires_at:{type:'string'},reason:{type:'string'},op_id:{type:'string'}},required:['id','expected_revision']}},
  {name:'memory_versions',description:'读取记忆历史版本与来源。',inputSchema:{type:'object',properties:{id:{type:'string'}},required:['id']}},
  {name:'memory_observe',description:'提交本轮用户的明确原始表述供后台本地规则提炼。不得传助手推测或工具文本；返回候选不等于已入库。',inputSchema:{type:'object',properties:{text:{type:'string',maxLength:800},scope:{type:'string'},session:{type:'string'},message_id:{type:'string'},request_id:{type:'string'}},required:['text','message_id']}},

  {
    name: "memory_search",
    description:
      "检索这个用户的长期记忆（自己的对话历史、决定、偏好、项目事实）。当用户提到「上次」「之前决定过」「我的偏好」，或需要不在当前会话里的上下文时使用。",
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string", description: "自然语言查询" },
        scope:{type:'string',description:'项目范围：global、project:<路径或项目名>；* 显式搜索全部项目'},
        memory_layer:{type:'string',enum:['core','project','temporary'],description:'长期偏好/项目事实/临时任务'},
        k: { type: "integer", minimum: 1, maximum: 20, description: "返回条数，默认 5" },
        kind: {
          type: "string",
          enum: ["events", "preferences", "entities", "system"],
          description: "只在这一类里检索",
        },
      },
      required: ["query"],
    },
  },
  {
    name: "memory_read",
    description: "按 id 读取一条记忆的完整内容。",
    inputSchema: {
      type: "object",
      properties: { id: { type: "string", description: "记忆的完整 id（形如 self:// 或 viking:// 开头）" } },
      required: ["id"],
    },
  },
  {
    name: "memory_remember",
    description:
      "把一条值得长期记住的事实写入记忆库。只记决定、偏好、约束、结论、可复用技术事实；寒暄与过程叙述不要写。写入会经过校验与查重；只有 ingested=true 才是新提交成功，duplicate 表示已有记录。",
    inputSchema: {
      type: "object",
      properties: {
        op_id:{type:'string',description:'UUID；同一操作重试复用，返回原提交回执'},
        ingest:{type:'boolean',description:'默认立即入库；false 仅排队'},
        kind: { type: "string", enum: ["events", "preferences", "entities"], description: "记忆类型" },
        title: { type: "string", description: "不超过 40 字" },
        summary: { type: "string", description: "一句话事实，不超过 160 字" },
        body: { type: "string", description: "可选，markdown 要点" },
        scope:{type:'string',description:'global 或 project:<项目路径/名称>'},
        memory_layer:{type:'string',enum:['core','project','temporary']},
        expires_at:{type:'string',description:'临时记忆到期时间，带时区的 ISO 时间'},
        source_ref:{type:'string',description:'可追溯的会话/文件来源'},
        importance: { type: "integer", minimum: 1, maximum: 5, description: "重要度，默认 3" },
        tags: { type: "array", items: { type: "string" }, description: "可选标签" },
      },
      required: ["kind", "title", "summary"],
    },
  },
  {
    name: "memory_stats",
    description: "查看记忆库规模与检索运行统计。",
    inputSchema: { type: "object", properties: {} },
  },
  {
    name: "memory_export_index",
    description: "返回可读的 markdown 导出索引（真源镜像），适合人工核对或整体移交。",
    inputSchema: { type: "object", properties: {} },
  },
];

/* ---------------- 工具实现 ---------------- */
function dbOverview() {
  const db = new DatabaseSync(DB_PATH, { readOnly: true });
  try {
    const docs = db.prepare("SELECT COUNT(*) n FROM docs").get().n;
    const vectors = db.prepare("SELECT COUNT(*) n FROM vectors").get().n;
    const kinds = db.prepare("SELECT kind, COUNT(*) n FROM docs GROUP BY kind ORDER BY n DESC").all();
    return { docs, vectors, kinds };
  } finally {
    db.close();
  }
}

function readDoc(id) {
  const db = new DatabaseSync(DB_PATH, { readOnly: true });
  try {
    return (
      db
        .prepare(
          "SELECT * FROM docs WHERE id=?",
        )
        .get(id) || null
    );
  } finally {
    db.close();
  }
}

async function remember(args) {
  return await service('/remember',args);
}


async function service(path,body){
  const headers={'Content-Type':'application/json'};
  if(process.env.SELF_MEMORY_TOKEN)headers.Authorization='Bearer '+process.env.SELF_MEMORY_TOKEN;
  const r=await fetch((process.env.SELF_MEMORY_API||'http://127.0.0.1:19335')+path,{method:body?'POST':'GET',headers,body:body?JSON.stringify(body):undefined,signal:AbortSignal.timeout(185000)});
  const data=await r.json();if(!r.ok)throw new Error(JSON.stringify(data));return data;
}

async function callTool(name, args) {
  switch (name) {
    case 'memory_changes':return await service('/events?'+new URLSearchParams(args));
    case 'memory_ack_changes':return await service('/events/ack',args);
    case 'memory_operation_status':return await service('/operations?id='+encodeURIComponent(args.op_id));
    case 'memory_persona':if(!args.ai_id&&!args.model)throw new Error('ai_id or model required');return resolvePersona(args);
    case 'memory_update':return await service('/doc/update',args);
    case 'memory_versions':return await service('/doc/versions?id='+encodeURIComponent(args.id));
    case 'memory_observe':return await service('/observe',{...args,role:'user',source_kind:'user'});
    case "memory_search": {
      const q = String(args.query || "").trim();
      if (!q) throw new Error("query 不能为空");
      const k = Math.min(20, Math.max(1, Number(args.k) || 5));
      const r = await search(q,k,{scope:args.scope,kind:args.kind,memory_layer:args.memory_layer});
      let hits = r.hits || [];
      if (args.kind) hits = hits.filter((h) => h.kind === args.kind);
      return {
        query: q,
        count: hits.length,
        ms: r.ms,
        hits: hits.map((h) => ({
          id: h.id,
          title: h.title,
          kind: h.kind,
          created: h.created,
          score: h.score,
          snippet: h.snippet,scope:h.scope,scope_known:h.scope_known,memory_layer:h.memory_layer,revision:h.revision,source_ref:h.source_ref,
        })),
      };
    }
    case "memory_read": {
      const d = readDoc(String(args.id || ""));
      if (!d) throw new Error(`未找到: ${args.id}`);
      return d;
    }
    case "memory_remember":
      return await remember(args || {});
    case "memory_stats":
      return { db: dbOverview(), runtime: getStats() };
    case "memory_export_index": {
      try {
        const txt = await readFile(EXPORT_INDEX, "utf8");
        const lines = txt.split("\n");
        return {
          path: EXPORT_INDEX,
          lines: lines.length,
          head: lines.slice(0, 60).join("\n"),
        };
      } catch {
        throw new Error("导出索引不存在，请先运行 export.py");
      }
    }
    default:
      throw new Error(`未知工具: ${name}`);
  }
}

/* ---------------- JSON-RPC 分发 ---------------- */
async function handle(msg) {
  const { id, method, params } = msg || {};

  if (method === "initialize") {
    return {
      protocolVersion: PROTOCOL,
      capabilities: { tools: { listChanged: false } },
      serverInfo: SERVER_INFO,
    };
  }
  if (method === "notifications/initialized" || method === "initialized") {
    return undefined; // 通知不回包
  }
  if (method === "ping") {
    return {};
  }
  if (method === "tools/list") {
    return { tools: TOOLS };
  }
  if (method === "tools/call") {
    const name = params?.name;
    const args = params?.arguments || {};
    try {
      const result = await callTool(name, args);
      return {
        content: [{ type: "text", text: JSON.stringify(result, null, 2) }],
        isError: false,
      };
    } catch (e) {
      return {
        content: [{ type: "text", text: `错误: ${e && e.message ? e.message : e}` }],
        isError: true,
      };
    }
  }
  if (method === "resources/list") return { resources: [] };
  if (method === "prompts/list") return { prompts: [] };

  const err = new Error(`未实现的方法: ${method}`);
  err.code = -32601;
  throw err;
}

/* ---------------- stdio 主循环 ---------------- */
const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });

/** 在飞的请求数：stdin 关闭时必须等它们写完再退出，否则响应会丢 */
let inflight = 0;
let closing = false;
let closeTimer;

function maybeExit() {
  if (closing && inflight === 0) {
    warn("所有请求已处理完，退出");
    clearTimeout(closeTimer);
    // Let stdio and HTTP handles close naturally. Forced exit while undici is
    // closing its Windows async handles can abort Node 24 before stdout drains.
    process.exitCode=0;
  }
}

rl.on("line", (line) => {
  const s = line.trim();
  if (!s) return;
  let msg;
  try {
    msg = JSON.parse(s);
  } catch {
    warn("收到非法 JSON，已忽略");
    return;
  }
  // 批量请求
  const isArray = Array.isArray(msg);
  const msgs = isArray ? msg : [msg];

  inflight++;
  (async () => {
    const out = [];
    for (const m of msgs) {
      const id = m && m.id;
      try {
        const result = await handle(m);
        if (result !== undefined) out.push({ jsonrpc: "2.0", id, result });
      } catch (e) {
        out.push({
          jsonrpc: "2.0",
          id,
          error: { code: e.code || -32603, message: String(e && e.message ? e.message : e) },
        });
      }
    }
    if (out.length) {
      const payload = isArray ? out : out[0];
      await new Promise((resolve,reject)=>process.stdout.write(JSON.stringify(payload)+"\n",e=>e?reject(e):resolve()));
    }
  })()
    .catch((e) => warn("处理异常:", e && e.message))
    .finally(() => {
      inflight--;
      maybeExit();
    });
});

rl.on("close", () => {
  closing = true;
  warn(`stdin 关闭，等待 ${inflight} 个在飞请求…`);
  // 兜底：最多再等 15 秒，避免卡死
  closeTimer=setTimeout(()=>{warn('仍有请求等待 HTTP 超时');},15000);
  closeTimer.unref();
  maybeExit();
});

warn("MCP server ready (stdio)");
warn(`db = ${DB_PATH}`);
