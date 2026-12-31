import {fileURLToPath as portablePath} from 'node:url';
const portableRoot = process.env.SELF_MEMORY_ROOT || portablePath(new URL('../', import.meta.url));
/**
 * self-memory 本地 HTTP 服务 —— 让任何 AI / 工具 / 语言都能接
 *
 * 只绑 127.0.0.1，不对外暴露；无第三方依赖（node:http + node:sqlite）。
 *
 * 端点：
 *   GET  /health                     健康检查 + 库统计
 *   POST /search   {query,k,kind}    混合检索
 *   GET  /doc?id=<viking-uri>        取单条全文
 *   GET  /stats                      运行统计
 *   POST /inbox    {ops:[...]}       写入收件箱（经校验，暂不入库）
 *
 * 启动：
 *   node server.mjs            # 默认 127.0.0.1:19335
 *   node server.mjs 19335      # 指定端口
 */
import { createServer } from "node:http";
import { appendFile, mkdir, readFile, open, link, unlink } from "node:fs/promises";
import { DatabaseSync } from "node:sqlite";
import { spawn, spawnSync } from "node:child_process";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { randomUUID, createHash } from "node:crypto";

import { DB_PATH, search, getStats, loadConfig, invalidateIndex } from "./search-core.mjs";
import { postFilter } from "./salience.mjs";
import {normalizeMetadata,visibility,scopeKey} from './metadata.mjs';
import {appendInbox} from './queue-client.mjs';
import {listPersonas,getPersona,resolvePersona,updatePersona,nativeStatus,PERSONA_VERSION} from './persona-store.mjs';
import {createAutoMemory} from './auto-memory.mjs';
import {handleFeed} from './event-feed.mjs';

const HOST = "127.0.0.1";
const PORT = Number(process.argv[2] || 19335);
const ROOT = process.env.SELF_MEMORY_ROOT || portableRoot;
const INBOX_DIR = join(ROOT, "shadow", "inbox");
const INBOX_FILE = join(INBOX_DIR, "ops.jsonl");
const PYTHON = process.env.SELF_MEMORY_PYTHON || "python";
const WRITE_SCRIPT = fileURLToPath(new URL("../write.py", import.meta.url));
const INGEST_TIMEOUT = Math.max(50, Number(process.env.SELF_MEMORY_INGEST_TIMEOUT_MS) || 180000);
const QUEUE_TIMEOUT = Math.max(50, Number(process.env.SELF_MEMORY_QUEUE_TIMEOUT_MS) || 30000);
const EMBED_MODEL = "bge-m3";
const migration=spawnSync(PYTHON,[fileURLToPath(new URL('../memory_store.py',import.meta.url)),'--db',DB_PATH],{windowsHide:true,encoding:'utf8',timeout:15000});
if(migration.status!==0)throw new Error('memory metadata migration failed: '+String(migration.stderr||migration.error).slice(0,300));


/** 回收站：删除时存一份完整快照（docs 行 + 分块 + 原始向量），可还原 */
function ensureTrash(db) {
  db.exec(
    "CREATE TABLE IF NOT EXISTS trash (" +
      "delete_id TEXT PRIMARY KEY, doc_id TEXT NOT NULL, title TEXT, deleted_at TEXT NOT NULL, " +
      "reason TEXT, payload TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1)",
  );
  db.exec(
    "CREATE TABLE IF NOT EXISTS trash_chunks (" +
      "delete_id TEXT NOT NULL, seq INTEGER NOT NULL, text TEXT NOT NULL, n_chars INTEGER, " +
      "model TEXT, dim INTEGER, vec BLOB, PRIMARY KEY (delete_id, seq))",
  );
  db.exec("CREATE INDEX IF NOT EXISTS idx_trash_doc ON trash(doc_id)");
}

/** 可选：设置 SELF_MEMORY_TOKEN 后，写操作必须带 Authorization: Bearer <token> */
const TOKEN = process.env.SELF_MEMORY_TOKEN || "";

const START = Date.now();

function json(res, code, obj) {
  const body = JSON.stringify(obj, null, 2);
  res.writeHead(code, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
    // 本地 API 绝不能被浏览器缓存：缓存住旧响应会让前端显示过期的召回/图谱结果
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    Pragma: "no-cache",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
  });
  res.end(body);
}

/** 墓碑表：记住"哪些 id 是被主动删掉的"，防止 ingest.py 下次又把它导回来 */
function ensureTombstones(db) {
  db.exec(
    "CREATE TABLE IF NOT EXISTS tombstones (" +
      "id TEXT PRIMARY KEY, deleted_at TEXT NOT NULL, reason TEXT)",
  );
}

/** 跑一次 write.py 入库（复用已验证的校验/查重/嵌入逻辑） */
let ingestQueue = Promise.resolve();
const runningBatches = new Map();
function runIngest(batch) {
  if (runningBatches.has(batch)) return runningBatches.get(batch);
  if (runningBatches.size >= 16) return Promise.resolve({ code: -3, out: "", err: "ingest-queue-full; batch retained" });
  let expired = false;
  let queueTimer;
  const queueDeadline = new Promise(resolve => {
    queueTimer = setTimeout(() => {
      expired = true;
      resolve({ code: -4, out: "", err: "ingest-queue-timeout; batch retained" });
    }, QUEUE_TIMEOUT);
  });
  const job = ingestQueue.then(() => {
    clearTimeout(queueTimer);
    if (expired) return { code: -4, out: "", err: "ingest-queue-timeout; batch retained" };
    return new Promise((resolve) => {
    const p = spawn(PYTHON, [WRITE_SCRIPT, "--root", ROOT, "--db", DB_PATH, "--batch", batch], {
      cwd: ROOT,
      env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
      windowsHide: true,
    });
    let out = "";
    let err = "";
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; p.kill(); }, INGEST_TIMEOUT);
    p.stdout.setEncoding("utf8");
    p.stderr.setEncoding("utf8");
    p.stdout.on("data", (d) => (out += d.toString("utf8")));
    p.stderr.on("data", (d) => (err += d.toString("utf8")));
    p.on("close", (code) => {
      clearTimeout(timer);
      resolve({ code: timedOut ? -2 : code, out: out.trim(), err: timedOut ? "ingest-timeout" : err.trim().slice(0, 400) });
    });
    p.on("error", (e) => { clearTimeout(timer); resolve({ code: -1, out: "", err: String(e.message) }); });
    });
  });
  ingestQueue = job.catch(() => {});
  const response = Promise.race([job, queueDeadline]);
  runningBatches.set(batch, response);
  job.then(() => runningBatches.delete(batch), () => runningBatches.delete(batch));
  return response;
}

async function publishBatch(batch, record) {
  // Publish a fully written file with an exclusive link: neither a consumer nor
  // a concurrent retry can observe a half-written JSON record or replace it.
  const temporary = batch + `.${randomUUID()}.tmp`;
  const file = await open(temporary, "wx");
  try {
    await file.writeFile(JSON.stringify(record) + "\n", "utf8");
    await file.sync();
  } finally { await file.close(); }
  try { await link(temporary, batch); }
  finally { await unlink(temporary).catch(() => {}); }
}

function getReceipt(opId) {
  const db = new DatabaseSync(DB_PATH, { readOnly: true });
  try {
    return db.prepare("SELECT op_id,payload_hash,status,doc_id,detail FROM write_receipts WHERE op_id=?").get(opId) || null;
  } catch (e) {
    if (String(e.message).includes("no such table")) return null;
    throw e;
  } finally { db.close(); }
}

function readBody(req, limit = 1 << 20) {
  return new Promise((resolve, reject) => {
    let n = 0;
    const parts = [];
    req.on("data", (c) => {
      n += c.length;
      if (n > limit) {
        reject(new Error("body too large"));
        req.destroy();
        return;
      }
      parts.push(c);
    });
    req.on("end", () => resolve(Buffer.concat(parts).toString("utf8")));
    req.on("error", reject);
  });
}

function authed(req) {
  if (!TOKEN) return true;
  const h = req.headers.authorization || "";
  return h === `Bearer ${TOKEN}`;
}

function dbStats() {
  const db = new DatabaseSync(DB_PATH, { readOnly: true });
  try {
    const one = (sql) => db.prepare(sql).get();
    const docs = one("SELECT COUNT(*) AS n FROM docs").n;
    const vectors = one("SELECT COUNT(*) AS n FROM vectors").n;
    const chunks = one("SELECT COUNT(*) AS n FROM chunks").n;
    const vectorsMissing = one("SELECT COUNT(*) AS n FROM chunks c LEFT JOIN vectors v ON v.chunk_rowid=c.rowid WHERE v.chunk_rowid IS NULL").n;
    const vectorModels = db.prepare("SELECT model,dim,COUNT(*) AS vectors FROM vectors GROUP BY model,dim").all();
    const kinds = db.prepare("SELECT kind, COUNT(*) n FROM docs GROUP BY kind ORDER BY n DESC").all();
    return { docs, vectors, kinds, chunks, vectorsMissing, autoMemoryEnabled:loadConfig().auto_memory?.enabled===true, pendingCandidates:one("SELECT COUNT(*) AS n FROM memory_candidates WHERE status='pending'").n,
      vectorCoverage: chunks ? Number(((chunks-vectorsMissing)/chunks).toFixed(4)) : 1,
      vectorModels };
  } finally {
    db.close();
  }
}

function getDoc(id) {
  const db = new DatabaseSync(DB_PATH, { readOnly: true });
  try {
    const doc = db
      .prepare("SELECT * FROM docs WHERE id=?")
      .get(id) || null;
    if(doc){const evidence=db.prepare("SELECT quote FROM memory_candidates WHERE doc_id=? AND status='approved' ORDER BY resolved_at DESC LIMIT 1").get(id);if(evidence)doc.evidence=evidence.quote;}
    return doc;
  } finally {
    db.close();
  }
}

const autoMemory=createAutoMemory({root:ROOT,dbPath:DB_PATH,api:`http://${HOST}:${PORT}`,token:TOKEN,loadConfig});
const server = createServer(async (req, res) => {
  const origins = [HOST, 'localhost'].map(host => 'http://' + host + ':' + PORT);
  if (!origins.includes('http://' + req.headers.host) ||
      (req.headers.origin && !origins.includes(req.headers.origin))) {
    res.writeHead(403); res.end(); return;
  }
  const url = new URL(req.url || "/", `http://${HOST}:${PORT}`);

  if (req.method === 'GET' && ['/', '/pond.html'].includes(url.pathname)) {
    const page = await readFile(new URL('../pond.html', import.meta.url));
    res.writeHead(200, {'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store'});
    res.end(page);
    return;
  }
  if (req.method === "OPTIONS") {
    res.writeHead(204, {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Headers": "Content-Type, Authorization",
      "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    });
    res.end();
    return;
  }

  try {
    if(req.method==='GET'&&url.pathname==='/personas'){
      let runtime=null;try{runtime=JSON.parse(await readFile(join(ROOT,'shadow','persona-runtime.json'),'utf8'));try{process.kill(runtime.pid,0);runtime.alive=runtime.version===PERSONA_VERSION}catch{runtime.alive=false}}catch{}
      return json(res,200,{items:listPersonas(),bindings:nativeStatus(),runtime,version:PERSONA_VERSION,routing:'model-family-provider-independent'});
    }
    if(req.method==='GET'&&url.pathname==='/persona'){
      try{return json(res,200,resolvePersona({ai_id:url.searchParams.get('ai_id')||undefined,model:url.searchParams.get('model')||undefined}))}
      catch(e){return json(res,400,{error:e.message})}
    }
    if(req.method==='POST'&&url.pathname==='/persona/update'){
      if(!authed(req))return json(res,401,{error:'unauthorized'});
      try{const body=JSON.parse(await readBody(req,32768));return json(res,200,updatePersona(body.ai_id,body))}
      catch(e){return json(res,e.status||400,{error:e.message})}
    }
    if(req.method==='GET'&&url.pathname==='/operations'){
      if(!authed(req))return json(res,401,{error:'unauthorized'});
      const opId=url.searchParams.get('id')||'';
      const receipt=getReceipt(opId);
      if(!receipt)return json(res,200,{op_id:opId,status:'pending-or-unknown',ingested:false});
      return json(res,200,{op_id:opId,status:receipt.status,id:receipt.doc_id,
        revision:receipt.doc_id?getDoc(receipt.doc_id)?.revision:null,
        ingested:['created','updated'].includes(receipt.status),detail:receipt.detail});
    }
    // Change delivery is pull-based: acknowledge only after durable receipt.
    if ((req.method==='GET'&&url.pathname==='/events') || (req.method==='POST'&&url.pathname==='/events/ack')) {
      if(!authed(req))return json(res,401,{error:'unauthorized'});
      try {
        const body=req.method==='POST'?JSON.parse(await readBody(req,8192)):Object.fromEntries(url.searchParams);
        const flag=(v,def)=>v===undefined?def:v===true||v==='true';
        const options={scope:body.scope||'global',include_global:flag(body.include_global,true),
          public_only:flag(body.public_only,false),include_unknown:flag(body.include_unknown,true)};
        return json(res,200,handleFeed(DB_PATH,options,body.consumer,req.method==='POST'?body.cursor:undefined));
      } catch(e){return json(res,400,{error:e.message})}
    }
    // ── 健康 ──
    if (req.method === "GET" && url.pathname === "/health") {
      const s = dbStats();
      return json(res, 200, {
        status: "ok",
        uptimeSec: Math.round((Date.now() - START) / 1000),
        capabilities:['memory-events-v1','unified-receipts','keyword-fallback'],
        db: DB_PATH,
        ...s,
        authRequired: Boolean(TOKEN),
      });
    }

    // ── 统计 ──
    if (req.method === "GET" && url.pathname === "/stats") {
      return json(res, 200, getStats());
    }

    // ── 记忆图谱：节点 + 相似度边（自研，不依赖 CDN / 外部服务）──
    if (req.method === "GET" && url.pathname === "/graph") {
      const limit = Math.min(600, Math.max(20, Number(url.searchParams.get("limit")) || 300));
      const topK = Math.min(6, Math.max(1, Number(url.searchParams.get("k")) || 2));
      const minSim = Math.min(0.99, Math.max(0.3, Number(url.searchParams.get("min_sim")) || 0.72));
      const t0 = Date.now();

      const db = new DatabaseSync(DB_PATH, { readOnly: true });
      try {
        const filters=visibility({scope:url.searchParams.get('scope')||'global',memory_layer:url.searchParams.get('memory_layer')||undefined,status:url.searchParams.get('status')||'active',include_expired:url.searchParams.get('include_expired')==='true',include_global:url.searchParams.get('include_global')!=='false'});
        const docs=db.prepare("SELECT id,title,kind,summary,created_at,importance,scope,memory_layer,revision FROM docs d WHERE "+filters.sql+" ORDER BY COALESCE(importance,3) DESC,created_at DESC LIMIT ?").all(...filters.args,limit);
        if (!docs.length) return json(res, 200, { nodes: [], edges: [], ms: 0 });

        // 每个文档取一个代表向量（分块向量求平均后归一化）
        const rows = db
          .prepare(
            "SELECT c.doc_id, v.dim, v.vec FROM chunks c JOIN vectors v ON v.chunk_rowid=c.rowid",
          )
          .all();
        const acc = new Map();
        let dim = 0;
        for (const r of rows) {
          if (!r.vec) continue;
          dim = r.dim;
          let a = acc.get(r.doc_id);
          if (!a) {
            a = { sum: new Float64Array(dim), n: 0 };
            acc.set(r.doc_id, a);
          }
          if (r.vec.byteLength !== dim * 4) continue;
          const f = new Float32Array(r.vec.buffer, r.vec.byteOffset, dim);
          for (let i = 0; i < dim; i++) a.sum[i] += f[i];
          a.n += 1;
        }

        const keep = [];
        for (const d of docs) {
          const a = acc.get(d.id);
          if (!a || !a.n) continue;
          let norm = 0;
          for (let i = 0; i < dim; i++) norm += a.sum[i] * a.sum[i];
          norm = Math.sqrt(norm) || 1e-9;
          const v = new Float32Array(dim);
          for (let i = 0; i < dim; i++) v[i] = a.sum[i] / norm;
          keep.push({ doc: d, v });
        }

        // kNN 边
        const edgeSet = new Map();
        for (let i = 0; i < keep.length; i++) {
          const si = [];
          for (let j = 0; j < keep.length; j++) {
            if (i === j) continue;
            let s = 0;
            const A = keep[i].v;
            const B = keep[j].v;
            for (let k = 0; k < dim; k++) s += A[k] * B[k];
            if (s >= minSim) si.push([j, s]);
          }
          si.sort((x, y) => y[1] - x[1]);
          for (const [j, s] of si.slice(0, topK)) {
            const a = Math.min(i, j);
            const b = Math.max(i, j);
            const key = a + "-" + b;
            if (!edgeSet.has(key) || edgeSet.get(key).w < s) {
              edgeSet.set(key, { a, b, w: Number(s.toFixed(4)) });
            }
          }
        }

        const nodes = keep.map((k, idx) => ({
          i: idx,
          id: k.doc.id,
          title: k.doc.title || "(无标题)",
          kind: k.doc.kind,scope:k.doc.scope,memory_layer:k.doc.memory_layer,revision:k.doc.revision,
          created: k.doc.created_at,
          importance: k.doc.importance ?? 3,
          summary: String(k.doc.summary || "").slice(0, 90),
        }));
        const edges = [...edgeSet.values()];
        return json(res, 200, {
          nodes,
          edges,
          ms: Date.now() - t0,
          total: docs.length,
          kept: keep.length,
          minSim,
          topK,
        });
      } finally {
        db.close();
      }
    }

    // ── 最近记忆（按入库时间倒序，供前端首屏用）──
    if (req.method === "GET" && url.pathname === "/recent") {
      const limit = Math.min(500, Math.max(1, Number(url.searchParams.get("limit")) || 12));
      const kind = url.searchParams.get("kind") || "";
      const db = new DatabaseSync(DB_PATH, { readOnly: true });
      try {
        const filters=visibility({scope:url.searchParams.get('scope')||'global',kind,memory_layer:url.searchParams.get('memory_layer')||undefined,status:url.searchParams.get('status')||'active',include_expired:url.searchParams.get('include_expired')==='true',include_global:url.searchParams.get('include_global')!=='false'});
        const rows=db.prepare('SELECT * FROM docs d WHERE '+filters.sql+' ORDER BY created_at DESC,id DESC LIMIT ?').all(...filters.args,limit);
        return json(res, 200, { count: rows.length, kind: kind || "all", items: rows });
      } finally {
        db.close();
      }
    }

    // ── 检索 ──
    if (req.method === "POST" && url.pathname === "/search") {
      const raw = await readBody(req);
      let body = {};
      try {
        body = JSON.parse(raw || "{}");
      } catch {
        return json(res, 400, { error: "invalid-json" });
      }
      const query = String(body.query || "").trim();
      if (!query) return json(res, 400, { error: "query-required" });
      const k = Math.min(50, Math.max(1, Number(body.k) || 5));
      // 长驻服务：每次检索都重建索引，避免缓存变脏（重建约 4–7 ms）
      invalidateIndex();
      const r = await search(query, k, {scope:body.scope,kind:body.kind,memory_layer:body.memory_layer,include_unknown:body.include_unknown,status:body.status,include_expired:body.include_expired,include_global:body.include_global,public_only:body.public_only,mode:body.mode,timeout_ms:body.timeout_ms,min_vec_score:body.min_vec_score});
      let hits = r.hits || [];

      return json(res, 200, {
        query,
        hits,
        ms: r.ms,
        candidates: r.candidates,
        terms: r.terms || [], mode:r.mode||"hybrid", degraded:r.degraded||null,
      });
    }


    if(req.method==='GET'&&url.pathname==='/scopes'){
      const db=new DatabaseSync(DB_PATH,{readOnly:true});
      try{return json(res,200,{items:db.prepare("SELECT scope,COUNT(*) n FROM docs GROUP BY scope UNION ALL SELECT 'global',0 WHERE NOT EXISTS(SELECT 1 FROM docs WHERE scope='global')").all()})}finally{db.close()}
    }
    if(req.method==='GET'&&url.pathname==='/doc/versions'){
      const id=url.searchParams.get('id'),current=getDoc(id);
      if(!current)return json(res,404,{error:'not-found'});
      const db=new DatabaseSync(DB_PATH,{readOnly:true});let rows;
      try{rows=db.prepare('SELECT * FROM doc_versions WHERE doc_id=? ORDER BY revision DESC LIMIT 50').all(id)}finally{db.close()}
      if(!rows.some(v=>v.revision===current.revision))rows.unshift({doc_id:id,revision:current.revision,snapshot:JSON.stringify(current),changed_at:current.created_at,reason:'原有记忆'});
      return json(res,200,{revision:current.revision,items:rows.map(r=>({...r,snapshot:JSON.parse(r.snapshot)}))});
    }
    if(req.method==='GET'&&url.pathname==='/candidates'){
      const db=new DatabaseSync(DB_PATH,{readOnly:true});
      try{
        let where='status=?',args=[url.searchParams.get('status')==='rejected'?'rejected':'pending'];
        const scope=url.searchParams.get('scope')||'*';
        if(scope!=='*'){where+=" AND (json_extract(payload,'$.scope')=? OR json_extract(payload,'$.scope')='global')";args.push(scopeKey(scope))}
        if(url.searchParams.get('memory_layer')){where+=" AND json_extract(payload,'$.memory_layer')=?";args.push(url.searchParams.get('memory_layer'))}
        const rows=db.prepare('SELECT * FROM memory_candidates WHERE '+where+' ORDER BY created_at DESC LIMIT 100').all(...args);
        return json(res,200,{items:rows.map(r=>({...r,payload:JSON.parse(r.payload),conflict_ids:JSON.parse(r.conflict_ids)}))});}finally{db.close()}
    }
    if(req.method==='POST'&&url.pathname==='/candidate/review'){
      if(!authed(req))return json(res,401,{error:'unauthorized'});
      const body=JSON.parse(await readBody(req));
      if(!['reject','reopen'].includes(body.decision))return json(res,400,{error:'invalid-decision'});
      const desired=body.decision==='reject'?'rejected':'pending',previous=body.decision==='reject'?'pending':'rejected';
      const db=new DatabaseSync(DB_PATH);
      try{const result=db.prepare('UPDATE memory_candidates SET status=?,auto_ready=0,resolved_at=? WHERE candidate_id=? AND status=?').run(desired,new Date().toISOString(),body.candidate_id,previous);
        return json(res,result.changes?200:409,{status:desired,changed:Boolean(result.changes)});}finally{db.close()}
    }
    if(req.method==='POST'&&url.pathname==='/observe'){
      if(!authed(req))return json(res,401,{error:'unauthorized'});
      try{return json(res,202,await autoMemory.observe(JSON.parse(await readBody(req))))}catch(e){return json(res,e.message.includes('conflict')?409:400,{error:e.message})}
    }

    // ── 取全文 ──
    if (req.method === "GET" && url.pathname === "/doc") {
      const id = url.searchParams.get("id");
      if (!id) return json(res, 400, { error: "id-required" });
      const doc = getDoc(id);
      if (!doc) return json(res, 404, { error: "not-found", id });
      return json(res, 200, doc);
    }

    // ── 收件箱（写入候选，经校验后落盘，暂不入库） ──
    if (req.method === "POST" && url.pathname === "/inbox") {
      if (!authed(req)) return json(res, 401, { error: "unauthorized" });
      const raw = await readBody(req);
      let body = {};
      try {
        body = JSON.parse(raw || "{}");
      } catch {
        return json(res, 400, { error: "invalid-json" });
      }
      const ops = Array.isArray(body.ops) ? body.ops : body.op ? [body.op] : [];
      if (!ops.length) return json(res, 400, { error: "ops-required" });

      const cfg = loadConfig();
      const { valid, rejected } = postFilter(ops, {
        minImportance: cfg.extraction?.min_importance ?? 3,
        maxSummary: cfg.extraction?.max_summary ?? 120,
      });

      if (valid.length) {
        await mkdir(INBOX_DIR, { recursive: true });
        const ts = new Date().toISOString();
        await appendInbox(INBOX_FILE,valid.map(op=>({op_id:randomUUID(),ts,source:'http',op})));
      }
      return json(res, 200, { accepted: valid.length, rejected: rejected.length, detail: rejected });
    }

    // ── 记一笔：校验后进收件箱，可选立刻入库 ──
    if (req.method === "POST" && ["/remember","/doc/update"].includes(url.pathname)) {
      if (!authed(req)) return json(res, 401, { error: "unauthorized" });
      const raw = await readBody(req);
      let body = {};
      try {
        body = JSON.parse(raw || "{}");
      } catch {
        return json(res, 400, { error: "invalid-json" });
      }
      let current=null;
      const opId=body.op_id===undefined?randomUUID():String(body.op_id).toLowerCase();
      if(!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(opId))return json(res,400,{error:'op-id-must-be-uuid'});
      const sorted=x=>Array.isArray(x)?x.map(sorted):x&&typeof x==='object'?Object.fromEntries(Object.keys(x).sort().map(k=>[k,sorted(x[k])])):x;
      const transport={...body};delete transport.op_id;delete transport.ingest;
      const requestHash=createHash('sha256').update(JSON.stringify(sorted({route:url.pathname,body:transport}))).digest('hex');
      const requestDb=new DatabaseSync(DB_PATH);let registeredBefore;
      try{
        const ins=requestDb.prepare('INSERT OR IGNORE INTO http_requests VALUES(?,?)').run(opId,requestHash);
        const registration=requestDb.prepare('SELECT request_hash FROM http_requests WHERE op_id=?').get(opId);
        if(registration.request_hash!==requestHash)return json(res,409,{error:'op-id-payload-conflict',op_id:opId});
        registeredBefore=!ins.changes;
      }finally{requestDb.close()}
      const cached=getReceipt(opId);
      if(registeredBefore&&cached)return json(res,cached.status==='conflict'?409:cached.status==='rejected'?400:200,{status:cached.status,id:cached.doc_id,revision:cached.doc_id?getDoc(cached.doc_id)?.revision:null,op_id:opId,queued:true,ingested:['created','updated'].includes(cached.status),replayed:true,err:cached.detail});
      if(url.pathname==='/doc/update'){
        current=getDoc(String(body.id||''));
        if(!current)return json(res,404,{error:'not-found'});
        if(!Number.isInteger(body.expected_revision))return json(res,400,{error:'expected-revision-required'});
        if(body.expected_revision!==current.revision){
          const done=registeredBefore?getReceipt(opId):null;
          if(done)return json(res,done.status==='conflict'?409:200,{status:done.status,id:done.doc_id,op_id:opId,ingested:done.status==='updated',replayed:true});
          return json(res,409,{error:'revision-conflict',revision:current.revision});
        }
        if(body.restore_revision){
          const db=new DatabaseSync(DB_PATH,{readOnly:true});let version;
          try{version=db.prepare('SELECT snapshot FROM doc_versions WHERE doc_id=? AND revision=?').get(current.id,body.restore_revision)}finally{db.close()}
          if(!version)return json(res,404,{error:'version-not-found'});
          body={...JSON.parse(version.snapshot),...body,id:current.id,reason:'恢复到版本 '+body.restore_revision};
        }
      }
      const combined={...(current||{}),...body};
      if(current&&(body.source_ref===undefined||body.restore_revision))combined.source_ref='manual:'+opId;
      let meta;try{meta=normalizeMetadata(combined,String(combined.kind||''))}catch(e){return json(res,400,{error:e.message})}
      const op={op:current?'UPDATE':'ADD',kind:String(combined.kind||'').toLowerCase(),
        title:String(combined.title||'').trim(),summary:String(combined.summary||'').trim(),body:String(combined.body||'').trim(),
        importance:Number(combined.importance??3),tags:Array.isArray(combined.tags)?combined.tags:typeof combined.tags==='string'?combined.tags.split(',').filter(Boolean):[],...meta};
      if(current)Object.assign(op,{target:current.id,expected_revision:body.expected_revision,reason:String(body.reason||'用户纠错').slice(0,300)});
      if(body.candidate_id){
        const db=new DatabaseSync(DB_PATH,{readOnly:true});let candidate;
        try{candidate=db.prepare('SELECT * FROM memory_candidates WHERE candidate_id=?').get(String(body.candidate_id))}finally{db.close()}
        if(!candidate||candidate.status!=='pending')return json(res,409,{error:'candidate-already-resolved'});
        if(!current&&!body.source_ref)op.source_ref=JSON.parse(candidate.payload).source_ref||'';
        if(!current&&JSON.parse(candidate.conflict_ids).length&&body.as_new!==true)return json(res,409,{error:'choose-correction-or-independent-memory'});
        op.candidate_id=candidate.candidate_id;
      }
      if (!["events", "preferences", "entities"].includes(op.kind) && !(current && op.kind==='system')) {
        return json(res, 400, { error: "kind-invalid", allowed: ["events", "preferences", "entities"] });
      }
      if (!op.title || !op.summary) return json(res, 400, { error: "title-and-summary-required" });
      if (!Number.isInteger(op.importance) || op.importance < 1 || op.importance > 5 || op.tags.some(t => typeof t !== "string")) {
        return json(res, 400, { error: "importance-or-tags-invalid" });
      }

      const cfg = loadConfig();
      const { valid, rejected } = postFilter([op], {
        minImportance: 1, // 页面写入由人把关，这里只挡格式
        maxSummary: cfg.extraction?.max_summary ?? 160,
      });
      if (!valid.length) return json(res, 400, { error: "rejected", detail: rejected });

      if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(opId)) {
        return json(res, 400, { error: "op-id-must-be-uuid" });
      }
      // The normalized op has only scalar values and a string array. Match Python's
      // sorted, UTF-8, compact JSON exactly so retries can verify payload identity.
      const hashOp = value => createHash("sha256").update(JSON.stringify(Object.fromEntries(Object.entries(value).sort(([a],[b]) => a < b ? -1 : a > b ? 1 : 0)))).digest("hex");
      const payloadHash = hashOp(valid[0]);
      const respondReceipt = (r, replayed = false, ingest = {}) => json(res, r.status === "conflict" ? 409 : r.status === "rejected" ? 400 : 200, {
        status: r.status, op_id: opId, id: r.doc_id || null, revision:r.doc_id?getDoc(r.doc_id)?.revision:null,
        queued: true, ingested: Boolean(["created", "updated"].includes(r.status) && r.doc_id),
        replayed, ingestExit: ingest.code ?? 0,
        log: (ingest.out || "").split("\n").filter(Boolean).slice(-6), err: r.detail || null,
      });
      const previous = getReceipt(opId);
      if (previous) {
        if (previous.payload_hash !== payloadHash && !registeredBefore) return json(res, 409, { error: "op-id-payload-conflict", op_id: opId });
        return respondReceipt(previous, true);
      }
      const processing = join(INBOX_DIR, "processing");
      await mkdir(processing, { recursive: true });
      const batch = join(processing, `batch-request-${opId}.jsonl`);
      try {
        await publishBatch(batch, { op_id: opId, ts: new Date().toISOString(), source: "pond", op: valid[0] });
      } catch (e) {
        if (e.code !== "EEXIST") throw e;
        let pending;
        try { pending = JSON.parse(await readFile(batch, "utf8")); } catch (readError) {
          const committed = getReceipt(opId);
          if (committed && (committed.payload_hash === payloadHash || registeredBefore)) return respondReceipt(committed, true);
          if (readError.code !== "ENOENT") throw readError;
        }
        if (pending && !registeredBefore && hashOp(pending.op) !== payloadHash) return json(res, 409, { error: "op-id-payload-conflict", op_id: opId });
        if (!pending) return json(res, 202, { status: "pending", op_id: opId, queued: true, ingested: false, id: null, err: "该操作正在处理或待恢复。" });
      }

      if (body.ingest === false) {
        return json(res, 200, { status: "pending", op_id: opId, queued: true, ingested: false, op: valid[0] });
      }
      const r = await runIngest(batch);

      // Only this operation's committed receipt can establish success and its id.
      const receipt = getReceipt(opId);
      if (receipt) return respondReceipt(receipt, false, r);
      return json(res, r.code === 9 ? 202 : 503, {
        status: "pending", op_id: opId, id: null,
        queued: true,
        ingested: false,
        ingestExit: r.code,
        log: r.out.split("\n").filter(Boolean).slice(-6),
        err: r.err || "本请求尚未提交，独立批次已保留，可重试处理。",
      });
    }

    // ── 删除：需要 confirm，写墓碑防止被重新导入 ──
    if (req.method === "DELETE" && url.pathname === "/doc") {
      if (!authed(req)) return json(res, 401, { error: "unauthorized" });
      const id = url.searchParams.get("id");
      if (!id) return json(res, 400, { error: "id-required" });
      const raw = await readBody(req).catch(() => "");
      let body = {};
      try {
        body = JSON.parse(raw || "{}");
      } catch {}
      if (String(body.confirm || "") !== "delete") {
        return json(res, 400, {
          error: "confirm-required",
          hint: '请求体需要 {"confirm":"delete"}',
        });
      }

      const db = new DatabaseSync(DB_PATH);
      try {
        ensureTombstones(db);
        ensureTrash(db);
        db.exec("PRAGMA foreign_keys=ON");db.exec("BEGIN IMMEDIATE");
        const row = db.prepare("SELECT * FROM docs WHERE id=?").get(id);
        if (!row) return json(res, 404, { error: "not-found", id });
        const chunks = db
          .prepare(
            "SELECT c.seq, c.text, c.n_chars, v.model, v.dim, v.vec " +
              "FROM chunks c LEFT JOIN vectors v ON v.chunk_rowid = c.rowid " +
              "WHERE c.doc_id=? ORDER BY c.seq",
          )
          .all(id);
        const deleteId = "trash-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
        const deletedAt = new Date().toISOString();
        // 整个删除必须是一个原子事务：中途失败不能留下"删了一半"的状态，
        // 也不能留下"快照写了但没删"或"删了却没快照"
        try {
          row.__versions=db.prepare('SELECT * FROM doc_versions WHERE doc_id=? ORDER BY revision').all(id);
          db.prepare(
            "INSERT INTO trash(delete_id,doc_id,title,deleted_at,reason,payload,version) VALUES(?,?,?,?,?,?,1)",
          ).run(deleteId, id, row.title || "", deletedAt, String(body.reason || "pond-delete"),
                JSON.stringify(row));
          const insChunk = db.prepare(
            "INSERT INTO trash_chunks(delete_id,seq,text,n_chars,model,dim,vec) VALUES(?,?,?,?,?,?,?)",
          );
          for (const c of chunks) {
            insChunk.run(deleteId, c.seq, c.text, c.n_chars ?? null,
                         c.model ?? null, c.dim ?? null, c.vec ?? null);
          }
          db.prepare("INSERT OR REPLACE INTO tombstones(id,deleted_at,reason) VALUES(?,?,?)").run(
            id,
            deletedAt,
            String(body.reason || "pond-delete"),
          );
          db.prepare(
            "DELETE FROM vectors WHERE chunk_rowid IN (SELECT rowid FROM chunks WHERE doc_id=?)",
          ).run(id);
          db.prepare("DELETE FROM chunks WHERE doc_id=?").run(id);
          db.prepare("DELETE FROM docs WHERE id=?").run(id);
          db.exec("COMMIT");
        } catch (e) {
          try {
            db.exec("ROLLBACK");
          } catch {}
          return json(res, 500, { error: "delete-failed", detail: String(e.message) });
        }
        try {
          db.exec("INSERT INTO fts(fts) VALUES('optimize')");
        } catch {}
        invalidateIndex();
        return json(res, 200, {
          deleted: true, id, title: row.title, chunksRemoved: chunks.length,
          delete_id: deleteId, restorable: true,
        });
      } finally {
        db.close();
      }
    }

    // ── 回收站：列表 ──
    if (req.method === "GET" && url.pathname === "/trash") {
      const db = new DatabaseSync(DB_PATH, { readOnly: true });
      try {
        // 只读连接不能建表：表还没建时按"空回收站"处理
        let rows = [];
        try {
          rows = db
            .prepare("SELECT delete_id,doc_id,title,deleted_at,reason,version FROM trash ORDER BY deleted_at DESC LIMIT 200")
            .all();
        } catch {
          rows = [];
        }
        return json(res, 200, { count: rows.length, items: rows });
      } finally {
        db.close();
      }
    }

    // ── 回收站：还原 ──
    if (req.method === "POST" && url.pathname === "/restore") {
      if (!authed(req)) return json(res, 401, { error: "unauthorized" });
      const raw = await readBody(req).catch(() => "");
      let body = {};
      try {
        body = JSON.parse(raw || "{}");
      } catch {}
      const deleteId = String(body.delete_id || "").trim();
      if (!deleteId) return json(res, 400, { error: "delete_id-required" });

      const db = new DatabaseSync(DB_PATH);
      try {
        ensureTrash(db);
        db.exec("PRAGMA foreign_keys = ON");
        db.exec("BEGIN IMMEDIATE");
        let t;
        try {
          t = db.prepare("SELECT * FROM trash WHERE delete_id=?").get(deleteId);
          if (!t) {
            db.exec("ROLLBACK");
            return json(res, 404, { error: "trash-not-found", delete_id: deleteId });
          }
          // ID 冲突一律拒绝，绝不覆盖现有数据
          if (db.prepare("SELECT 1 FROM docs WHERE id=?").get(t.doc_id)) {
            db.exec("ROLLBACK");
            return json(res, 409, { error: "conflict", detail: "同 ID 已存在，拒绝覆盖", id: t.doc_id });
          }

          const d = JSON.parse(t.payload);
          db.prepare(
            "INSERT INTO docs(id,kind,subtype,title,summary,body,source_path,created_at,mtime,n_chars,fields_json,has_privacy,importance,tags,provenance) " +
              "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
          ).run(d.id, d.kind ?? null, d.subtype ?? null, d.title ?? "", d.summary ?? "", d.body ?? "",
                d.source_path ?? null, d.created_at ?? null, d.mtime ?? Date.now() / 1000,
                d.n_chars ?? String(d.body || "").length, d.fields_json ?? null,
                d.has_privacy ?? 0, d.importance ?? 3, d.tags ?? null, d.provenance ?? null);
          const m=normalizeMetadata(d,d.kind);
          db.prepare('UPDATE docs SET memory_layer=?,scope=?,scope_known=?,status=?,expires_at=?,source_ref=?,revision=? WHERE id=?').run(m.memory_layer,m.scope,m.scope_known,m.status,m.expires_at,m.source_ref,d.revision||1,d.id);
          for(const v of d.__versions||[])db.prepare('INSERT INTO doc_versions VALUES(?,?,?,?,?)').run(d.id,v.revision,v.snapshot,v.changed_at,v.reason);


          const rows = db
            .prepare("SELECT * FROM trash_chunks WHERE delete_id=? ORDER BY seq")
            .all(deleteId);
          let vecOk = 0, vecSkip = 0;
          for (const c of rows) {
            const cur = db
              .prepare("INSERT INTO chunks(doc_id,seq,text,n_chars) VALUES(?,?,?,?)")
              .run(t.doc_id, c.seq, c.text, c.n_chars ?? String(c.text).length);
            if (c.vec && c.dim && c.model === EMBED_MODEL) {
              db.prepare("INSERT INTO vectors(chunk_rowid,model,dim,vec) VALUES(?,?,?,?)")
                .run(cur.lastInsertRowid, c.model, c.dim, c.vec);
              vecOk++;
            } else {
              vecSkip++;  // 模型换代或没存向量：只恢复文本+FTS，语义检索待重建
            }
          }
          // 只消费这一条快照；其它删除记录不受影响
          db.prepare("DELETE FROM trash_chunks WHERE delete_id=?").run(deleteId);
          db.prepare("DELETE FROM trash WHERE delete_id=?").run(deleteId);
          db.exec("COMMIT");

          try {
            db.exec("INSERT INTO fts(fts) VALUES('optimize')");
          } catch {}
          invalidateIndex();
          return json(res, 200, {
            restored: true, id: t.doc_id, title: t.title, chunks: rows.length,
            vectorsRestored: vecOk, vectorsSkipped: vecSkip,
            note: vecSkip ? "部分向量未恢复（模型不兼容），语义检索需重建" : "完整恢复",
          });
        } catch (e) {
          try {
            db.exec("ROLLBACK");
          } catch {}
          return json(res, 500, { error: "restore-failed", detail: String(e.message) });
        }
      } finally {
        db.close();
      }
    }

    // ── 回收站：彻底删除（不可恢复）──
    if (req.method === "DELETE" && url.pathname === "/trash") {
      if (!authed(req)) return json(res, 401, { error: "unauthorized" });
      const deleteId = url.searchParams.get("delete_id");
      if (!deleteId) return json(res, 400, { error: "delete_id-required" });
      const raw = await readBody(req).catch(() => "");
      let body = {};
      try {
        body = JSON.parse(raw || "{}");
      } catch {}
      if (String(body.confirm || "") !== "purge") {
        return json(res, 400, {
          error: "confirm-required",
          hint: '彻底删除需要 {"confirm":"purge"}',
        });
      }
      const db = new DatabaseSync(DB_PATH);
      try {
        ensureTrash(db);
        const t = db.prepare("SELECT doc_id,title FROM trash WHERE delete_id=?").get(deleteId);
        if (!t) return json(res, 404, { error: "trash-not-found", delete_id: deleteId });
        db.exec("BEGIN IMMEDIATE");
        try {
          db.prepare("DELETE FROM trash_chunks WHERE delete_id=?").run(deleteId);
          db.prepare("DELETE FROM trash WHERE delete_id=?").run(deleteId);
          db.exec("COMMIT");
        } catch (e) {
          try { db.exec("ROLLBACK"); } catch {}
          return json(res, 500, { error: "purge-failed", detail: String(e.message) });
        }
        return json(res, 200, { purged: true, delete_id: deleteId, id: t.doc_id, title: t.title });
      } finally {
        db.close();
      }
    }

    // ── 墓碑列表 ──
    if (req.method === "GET" && url.pathname === "/tombstones") {
      const db = new DatabaseSync(DB_PATH, { readOnly: true });
      try {
        let rows = [];
        try {
          rows = db.prepare("SELECT id,deleted_at FROM tombstones ORDER BY deleted_at DESC LIMIT 200").all();
        } catch {
          rows = [];
        }
        return json(res, 200, { count: rows.length, items: rows });
      } finally {
        db.close();
      }
    }

    return json(res, 404, {
      error: "not-found",
      endpoints: [
        "GET /health",
        "GET /stats",
        "GET /recent?limit=",
        "POST /search",
        "GET /doc?id=",
        "DELETE /doc?id=",
        "POST /remember",
        "POST /inbox",
        "GET /tombstones",
        "GET /trash",
        "POST /restore",
      ],
    });
  } catch (e) {
    return json(res, 500, { error: String(e && e.message ? e.message : e) });
  }
});

server.listen(PORT, HOST, () => {
  if (process.env.SELF_MEMORY_AUTO === "1") autoMemory.start().then(() => autoMemory.pump()).catch(e=>console.error("auto-memory start:",e.message));
  console.log(`[self-memory] listening on http://${HOST}:${PORT}`);
  console.log(`[self-memory] db = ${DB_PATH}`);
  console.log(`[self-memory] auth = ${TOKEN ? "token required for writes" : "open (localhost only)"}`);
});
