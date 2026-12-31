import {fileURLToPath as portablePath} from 'node:url';
const portableRoot = process.env.SELF_MEMORY_ROOT || portablePath(new URL('../', import.meta.url));
/**
 * self-memory 检索核心 v2（Node 侧，只读、零 LLM 成本）
 *
 * v2 相比 v1 的升级：
 *   1. 关键词提取分档：ASCII 标识符走 FTS（高精度），长中文句子交给向量
 *      —— trigram 对整段中文等于"整串子串匹配"，长句几乎必然落空
 *   2. 时间衰减加权（越新越优先，与旧系统 hotness 思路对齐）
 *   3. MMR 多样性：避免 Top5 全是同一个主题
 *   4. 分数阈值：弱命中直接丢弃，不用噪声填满 5 条
 *   5. 查询缓存：同一问题 5 分钟内复用向量，省一次嵌入调用
 *   6. 运行统计：写入 shadow/stats.json，随时可查成本与命中率
 */
import { DatabaseSync } from "node:sqlite";
import { readFileSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import {visibility,scopeKey} from './metadata.mjs';

const MEMORY_ROOT = process.env.SELF_MEMORY_ROOT || portableRoot;
export const DB_PATH = process.env.SELF_MEMORY_DB || join(MEMORY_ROOT, "selfmem.db");
const PLUGIN_DIR = process.env.SELF_MEMORY_CONFIG_DIR || join(MEMORY_ROOT, "shadow-plugin");
const CONFIG_PATH = join(PLUGIN_DIR, "config.json");
const STATS_PATH = join(MEMORY_ROOT, "shadow", "stats.json");

const OLLAMA_URL = process.env.SELF_MEMORY_OLLAMA_URL || "http://127.0.0.1:11434/v1/embeddings";
const EMBED_MODEL = "bge-m3";

const DEFAULTS = {
  retrieval: {
    w_vec: 0.72, w_fts: 0.28, top_k: 5, min_score: 0.55,
    recency_boost: 0.06, recency_half_life_days: 14,
    mmr_lambda: 0.78, cache_ttl_sec: 300, warmup: true,
  },
  keywords: { ascii_min_len: 2, cjk_short_max: 6, cjk_min_len: 3, max_terms: 8 },
};

/* 时间衰减 + 遗忘曲线参数。必须与 decay.py 的 DEFAULTS 保持一致：
   两条链路共用同一套公式，A/B 对比才有意义。 */
const DECAY_DEFAULTS = {
  half_life_days: 14,
  age_floor: 0.55,
  importance_span: 2,
  base_strength_days: 30,
  strength_recall_gain: 1,
  forget_threshold: 0.15,
  protect_layers: ["core"],
};

/* ---- 与 decay.py 逐位一致的纯函数 ---- */
function parseTime(value) {
  if (value === null || value === undefined) return null;
  const s = String(value).trim();
  if (!s) return null;
  const t = /^\d{4}-\d{2}-\d{2}$/.test(s) ? Date.parse(`${s}T00:00:00Z`) : Date.parse(s);
  return Number.isFinite(t) ? t : null;
}

function ageDays(created, lastAccess, nowMs) {
  const c = parseTime(created);
  const a = parseTime(lastAccess);
  if (c === null && a === null) return 0;
  const start = Math.max(c === null ? -Infinity : c, a === null ? -Infinity : a);
  return Math.max(0, (nowMs - start) / 86400000);
}

function halfLife(importance, base, span) {
  const lv = Math.min(5, Math.max(1, Number(importance ?? 3)));
  return base * Math.pow(2, (lv - 3) / span);
}

function ageWeight(age, hl, floor) {
  const f = Math.min(1, Math.max(0, Number(floor)));
  if (!(hl > 0)) return 1;
  return f + (1 - f) * Math.pow(0.5, Math.max(0, age) / hl);
}

/* 排序用衰减权重：只看年龄和重要度，不看查询。 */
export function decayWeight(row, nowMs = Date.now(), D = DECAY_DEFAULTS) {
  const age = ageDays(row.created_at, row.last_access_at, nowMs);
  const hl = halfLife(row.importance, D.half_life_days, D.importance_span);
  return ageWeight(age, hl, D.age_floor);
}


let cfgCache = null;
let cfgMtime = 0;

export function loadConfig() {
  try {
    const mt = statSync(CONFIG_PATH).mtimeMs;
    if (cfgCache && cfgMtime === mt) return cfgCache;
    const raw = JSON.parse(readFileSync(CONFIG_PATH, "utf8"));
    cfgCache = {
      retrieval: { ...DEFAULTS.retrieval, ...(raw.retrieval || {}) },
      keywords: { ...DEFAULTS.keywords, ...(raw.keywords || {}) },
      decay: { ...DECAY_DEFAULTS, ...(raw.decay || {}) },
      // 新增段必须显式透传：这里以前只挑了三段，persona/injection 会被静默丢掉
      injection: raw.injection || {},
      persona: raw.persona || {},
      extraction: raw.extraction || { enabled: false },
      auto_memory:raw.auto_memory||{enabled:false},
    };
    cfgMtime = mt;
    return cfgCache;
  } catch {
    if (!cfgCache) cfgCache = { ...DEFAULTS, extraction: { enabled: false } };
    return cfgCache;
  }
}

/* ---------- 索引缓存 ---------- */
let idxCache = null;

/**
 * 持久只读连接。
 *
 * WAL 模式下写入落在 selfmem.db-wal，主库的 mtime 在 checkpoint 前不变，
 * 所以**不能**用文件 mtime 判断索引是否过期（会导致写入后立即搜索搜不到）。
 * 正确做法是在同一个持久连接上比较 `PRAGMA main.data_version`
 * —— 其它连接提交后这个值会变，重建索引即可。
 */
let reader = null;

function getReader() {
  if (!reader) {
    reader = new DatabaseSync(DB_PATH, { readOnly: true });
    try {
      reader.exec("PRAGMA busy_timeout = 3000");
    } catch {}
  }
  return reader;
}

function dataVersion(db) {
  try {
    return db.prepare("PRAGMA main.data_version").get().data_version;
  } catch (e) {
    idxCache=null;throw e;
  }
}

/** 用给定连接构建向量索引（不自行开关连接、不发布缓存） */
function buildIndex(db) {
  const rows = db.prepare("SELECT chunk_rowid, model, dim, vec FROM vectors").all();
  if (!rows.length) return { ids: [], mat: new Float32Array(0), norm: new Float32Array(0), n: 0, dim: 0 };
  const dim = rows[0].dim;
  const n = rows.length;
  const ids = new Array(n);
  const mat = new Float32Array(n * dim);
  const norm = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    ids[i] = rows[i].chunk_rowid;
    const buf = rows[i].vec;
    // 防御：BLOB 长度必须与声明的维度一致，否则跳过（避免脏数据把整次检索带崩）
    if (rows[i].model!==EMBED_MODEL || rows[i].dim!==dim || !buf || buf.byteLength !== dim * 4) continue;
    const src = new Float32Array(buf.buffer, buf.byteOffset, dim);
    let s = 0;
    for (let d = 0; d < dim; d++) s += src[d] * src[d];
    if(!Number.isFinite(s)||s<=0)continue;
    const nrm = Math.sqrt(s);
    norm[i] = nrm;
    const base = i * dim;
    for (let d = 0; d < dim; d++) mat[base + d] = src[d] / nrm;
  }
  return { ids, mat, norm, n, dim };
}

/**
 * 丢弃索引缓存，下次检索强制重建。
 *
 * 为什么需要：长驻进程（REST 服务）里 `data_version` 有时捕捉不到写入
 * 引起的变化窗口；而 chunks.rowid 没有 AUTOINCREMENT，被删后可能复用，
 * 旧缓存里的 rowid 会指向新分块 → 向量与内容错配、排序错乱。
 * 索引重建只要几毫秒，服务端每次检索前调用它最稳。
 */
export function invalidateIndex() {
  idxCache = null;
}

/**
 * 取一个"索引与数据库版本一致"的快照。
 * 版本检查 + 索引构建 + 查询在同一事务内完成；结束后再验证一次版本，
 * 若期间有并发提交则丢弃缓存重试。
 */
export function withSearchSnapshot(run) {
  const db = getReader();
  for (let attempt = 0; attempt < 3; attempt++) {
    const before = dataVersion(db);
    let next;
    let result;
    db.exec("BEGIN");
    try {
      next = idxCache && idxCache.dataVersion === before ? idxCache : buildIndex(db);
      result = run(db, next);
      db.exec("COMMIT");
    } catch (e) {
      try {
        db.exec("ROLLBACK");
      } catch {}
      idxCache = null;
      throw e;
    }
    if (dataVersion(db) !== before) {
      idxCache = null;
      continue; // 计算期间有提交，重来
    }
    idxCache = { ...next, dataVersion: before };
    return result;
  }
  // Under continuous writes use one uncached read snapshot, never a mixed view.
  db.exec('BEGIN');
  try {const result=run(db,buildIndex(db));db.exec('COMMIT');idxCache=null;return result;}
  catch(e){db.exec('ROLLBACK');idxCache=null;throw e;}
}

/* ---------- 回忆记录（复习强化） ---------- */

/**
 * 记一次「被回忆」：access_count +1、last_access_at 刷新。
 *
 * 只在该记忆真正被注入上下文后调用——被检索命中但没用上的不算复习，
 * 否则噪声会不断给垃圾记忆续命。写连接独立于读快照，失败不影响对话。
 *
 * 注意：这两列不在 memory_events 的触发条件里，因此不会产生变更事件噪声。
 */
export function recordAccess(ids, at = new Date().toISOString()) {
  if (!Array.isArray(ids) || !ids.length) return 0;
  const db = new DatabaseSync(DB_PATH);
  let n = 0;
  try {
    db.exec("PRAGMA busy_timeout=3000");
    const stmt = db.prepare(
      "UPDATE docs SET access_count=COALESCE(access_count,0)+1, last_access_at=? WHERE id=? AND status='active'",
    );
    db.exec("BEGIN IMMEDIATE");
    for (const id of ids) {
      if (typeof id === "string" && id) n += stmt.run(at, id).changes ? 1 : 0;
    }
    db.exec("COMMIT");
  } catch (e) {
    try { db.exec("ROLLBACK"); } catch {}
    throw e;
  } finally {
    db.close();
  }
  return n;
}

/* ---------- 嵌入（带查询缓存） ---------- */
const embCache = new Map(); // text -> { vec, at }

export async function embed(text, timeoutMs = 20000, signal) {
  const cfg = loadConfig();
  const key = text.trim();
  const hit = embCache.get(key);
  if (hit && Date.now() - hit.at < cfg.retrieval.cache_ttl_sec * 1000) {
    stats.embedCacheHits++;
    return hit.vec;
  }
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const res = await fetch(OLLAMA_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model: EMBED_MODEL, input: [text] }),
      signal: signal?AbortSignal.any([ctl.signal,signal]):ctl.signal,
    });
    if (!res.ok) throw new Error(`embed http ${res.status}`);
    const data = await res.json();
    const vec = data.data[0].embedding;
    stats.embedCalls++;
    embCache.set(key, { vec, at: Date.now() });
    if (embCache.size > 200) {
      const oldest = [...embCache.entries()].sort((a, b) => a[1].at - b[1].at)[0];
      if (oldest) embCache.delete(oldest[0]);
    }
    return vec;
  } finally {
    clearTimeout(timer);
  }
}

/* ---------- 运行统计 ---------- */
const stats = {
  embedCalls: 0,
  embedCacheHits: 0,
  searches: 0,
  totalMs: 0,
  lastAt: "",
  lastHits: 0,
  lastQuery: "",
};

export function getStats() {
  return {
    ...stats,
    avgMs: stats.searches ? Math.round(stats.totalMs / stats.searches) : 0,
    cacheHitRate: stats.embedCalls + stats.embedCacheHits
      ? Number((stats.embedCacheHits / (stats.embedCalls + stats.embedCacheHits)).toFixed(3))
      : 0,
  };
}

function dumpStats() {
  try {
    writeFileSync(STATS_PATH, JSON.stringify(getStats(), null, 2), "utf8");
  } catch {}
}

/* ---------- 关键词提取（分档） ---------- */
/** 中文虚词/疑问词：当关键词只会引入噪声 */
const CJK_STOP = new Set([
  "怎么", "怎么改", "如何", "什么", "哪些", "是否", "可以", "这个", "那个", "我们", "你们",
  "等等", "一下", "还是", "就是", "然后", "现在", "已经", "需要", "问题", "东西", "时候",
]);

/**
 * 只把"高精度 token"交给 FTS：
 *   - ASCII/数字/标识符（OpenViking、bge-m3、1933）：长度 >= ascii_min_len
 *   - 短中文词（备份脚本、记忆中心）：3 ~ 6 字，才当关键词
 * 长中文句子不拆 —— trigram 对长串是整串子串匹配，拆了也是噪声。
 */
export function extractTerms(query, kwCfg = loadConfig().keywords) {
  const out = new Set();
  const tokens = String(query).match(/[A-Za-z0-9][A-Za-z0-9._+#-]*|[\u4e00-\u9fff]+/g) || [];
  for (const t of tokens) {
    const isCJK = /[\u4e00-\u9fff]/.test(t);
    if (!isCJK) {
      if (t.length >= kwCfg.ascii_min_len) out.add(t);
      continue;
    }
    if (t.length < 2 || t.length > kwCfg.cjk_short_max) continue;
    if (CJK_STOP.has(t)) continue;
    out.add(t);
    if (out.size >= kwCfg.max_terms) break;
  }
  return [...out].slice(0, kwCfg.max_terms);
}

/* ---------- 常驻偏好（人设级注入兜底） ---------- */
/**
 * 直接按日期取最近的偏好条目，不做语义检索。
 *
 * 为什么需要：人设级设定不能依赖"当前这句话能不能匹配上"——
 * 换一个话题就不该把「说话要可爱」丢掉。所以启动时无条件取一批。
 */
export function listPreferences(limit = 5) {
  const n = Math.max(1, Math.min(20, Number(limit) || 5));
  try {
    const db = getReader();
    const rows = db
      .prepare(
        `SELECT id, title, summary, created_at
           FROM docs
          WHERE kind = 'preferences' AND memory_layer='core' AND scope='global' AND status='active' AND expires_at IS NULL AND summary IS NOT NULL AND summary <> ''
          ORDER BY created_at DESC
          LIMIT ?`,
      )
      .all(n);
    return rows.map((r) => ({
      id: r.id,
      title: r.title,
      summary: String(r.summary || "").replace(/\s+/g, " ").slice(0, 160),
      created: r.created_at,
    }));
  } catch {
    return [];
  }
}

/* ---------- 主检索 ---------- */
export async function search(query, topK, options={}) {
  const cfg = loadConfig();
  const R = cfg.retrieval;
  const k = topK || R.top_k;
  const t0 = Date.now();

  // 先把查询向量算好（异步），再取快照 —— 避免等嵌入期间索引已过期
  let qv=[],degraded=null;
  if(options.mode!=='keyword') {
    try {qv=await embed(query,Math.max(50,Math.min(20000,Number(options.timeout_ms)||20000)),options.signal);}
    catch(e){if(options.signal?.aborted)throw e;degraded='embed-unavailable';}
  }
  if(options.signal?.aborted)throw new Error('search-aborted');
  let qn = 0;
  for (let d = 0; d < qv.length; d++) qn += qv[d] * qv[d];
  qn = Math.sqrt(qn) || 1e-9;

  const termList = extractTerms(query);

  return withSearchSnapshot((db, idx) => {
    const useVector=!!(idx?.n&&idx.dim&&qv.length===idx.dim);
    if(qv.length&&!useVector)degraded='index-incompatible';

    // 1) 向量召回
    const allowedQuery=visibility(options);
    const allowed=new Set(db.prepare(`SELECT c.rowid rid FROM chunks c JOIN docs d ON d.id=c.doc_id WHERE ${allowedQuery.sql}`).all(...allowedQuery.args).map(r=>r.rid));
    const vecScore = new Map();
    for (let i = 0; useVector && i < idx.n; i++) {
      if(!idx.norm[i]||!allowed.has(idx.ids[i]))continue;
      const base = i * idx.dim;
      let s = 0;
      for (let d = 0; d < idx.dim; d++) s += idx.mat[base + d] * qv[d];
      if(s/qn>=(options.min_vec_score??-1))vecScore.set(idx.ids[i], s / qn);
    }

    // 2) 关键词召回（bm25 量级 × 词覆盖度）
    const ftsSum = new Map();
    const ftsCnt = new Map();
    for (const t of termList) {
      const safe = t.replace(/"/g, " ").trim();
      if (!safe) continue;
      let rows;
      try {
        rows = /^[\u4e00-\u9fff]{2}$/.test(safe)
          ? db.prepare(`SELECT c.rowid AS rid,-1.0 AS s FROM chunks c JOIN docs d ON d.id=c.doc_id
              WHERE ${allowedQuery.sql} AND (instr(d.title,?)>0 OR instr(c.text,?)>0) LIMIT 120`)
              .all(...allowedQuery.args,safe,safe)
          : db
          .prepare(`SELECT fts.rowid AS rid,bm25(fts) AS s FROM fts
            JOIN chunks c ON c.rowid=fts.rowid JOIN docs d ON d.id=c.doc_id
            WHERE fts MATCH ? AND ${allowedQuery.sql} ORDER BY s LIMIT 120`)
          .all(`"${safe}"`,...allowedQuery.args);
      } catch {
        continue;
      }
      for (const r of rows) {
        const rid = Number(r.rid);
        if(!allowed.has(rid))continue;
        const mag = Math.max(0, -Number(r.s));
        ftsSum.set(rid, (ftsSum.get(rid) ?? 0) + mag);
        ftsCnt.set(rid, (ftsCnt.get(rid) ?? 0) + 1);
      }
    }
    const nTerms = Math.max(1, termList.length);
    let fRawMax = 0;
    for (const v of ftsSum.values()) fRawMax = Math.max(fRawMax, v);
    const ftsScore = new Map();
    if (fRawMax > 0) {
      for (const [rid, sum] of ftsSum) {
        const coverage = (ftsCnt.get(rid) ?? 1) / nTerms;
        ftsScore.set(rid, (sum / fRawMax) * coverage);
      }
    }

    // 3) 合并
    const all = new Set([...vecScore.keys(), ...ftsScore.keys()]);
    if (!all.size) return { hits: [], ms: Date.now() - t0, candidates: 0, terms: termList };

    let vmax = 0;
    let fmax = 0;
    for (const id of all) {
      vmax = Math.max(vmax, vecScore.get(id) ?? 0);
      fmax = Math.max(fmax, ftsScore.get(id) ?? 0);
    }
    vmax = vmax || 1;
    fmax = fmax || 1;

    const list = [...all];
    const ph = list.map(() => "?").join(",");
    const meta = new Map();
    for (const r of db
      .prepare(
        `SELECT c.rowid AS rid, c.doc_id, c.text, d.title, d.kind, d.created_at, d.summary,d.scope,d.scope_known,d.memory_layer,d.revision,d.expires_at,d.source_ref,
                d.importance,d.access_count,d.last_access_at
         FROM chunks c JOIN docs d ON d.id=c.doc_id WHERE c.rowid IN (${ph})`,
      )
      .all(...list)) {
      meta.set(Number(r.rid), r);
    }

    // 时间衰减（排序用）：越新越优先，但保留地板，别让半年前的强相关被挤没。
    // 公式与 decay.py 一致：floor + (1-floor) * 0.5^(age/half_life)，按 importance 伸缩半衰期。
    const now = Date.now();
    const D = cfg.decay || DECAY_DEFAULTS;
    const ageWeightOf = (m) => decayWeight(m, now, D);

    const best = new Map();
    for (const rid of list) {
      const m = meta.get(rid);
      if (!m) continue;
      const base =
        (useVector?R.w_vec:0) * ((vecScore.get(rid) ?? 0) / vmax) + (useVector?R.w_fts:1) * ((ftsScore.get(rid) ?? 0) / fmax);
      // score = 衰减后的排序分；base = 原始相关性，保留给阈值判断。
      const decay = ageWeightOf(m);
      const sc = base * decay * (m.scope_known?1:.96);
      const cur = best.get(m.doc_id);
      if (!cur || sc > cur.score) {
        best.set(m.doc_id, {
          rid,
          id: m.doc_id,
          title: m.title,
          kind: m.kind,
          scope:m.scope,scope_known:m.scope_known,memory_layer:m.memory_layer,revision:m.revision,expires_at:m.expires_at,source_ref:m.source_ref,
          created: m.created_at,
          score: Number(sc.toFixed(4)),
          base: Number(base.toFixed(4)),
          decay: Number(decay.toFixed(4)),
          vec: Number((vecScore.get(rid) ?? 0).toFixed(4)),
          fts: Number((ftsScore.get(rid) ?? 0).toFixed(4)),
          snippet: String(m.summary || m.text || "").replace(/\s+/g, " ").slice(0, 160),
        });
      }
    }

    // 4) 阈值过滤：bge-m3 对无关中文文本的余弦基线约 0.55，绝对阈值几乎筛不掉，
    //    因此以「相对 Top1 的比例」为主，绝对下限只兜底。
    //    注意用 base（未衰减）而不是 score 过阈值——衰减只该改排序，不该改准入，
    //    否则所有老记忆都会被踢出召回。
    const allSorted = [...best.values()].sort((a, b) => b.score - a.score);
    const selectedScope=options.scope==='*'?'*':scopeKey(options.scope);
    const groups=selectedScope!=='global'&&selectedScope!=='*'&&options.include_global!==false
      ? [allSorted.filter(h=>h.scope===selectedScope),allSorted.filter(h=>h.scope!==selectedScope)]:[allSorted];
    let cands=[];
    for(const group of groups){
      const topBase=group.reduce((mx,h)=>Math.max(mx,h.base||0),0);
      const floor=Math.max(R.min_score,topBase*(R.min_score_ratio??.9));
      cands.push(...group.filter(h=>(h.base??h.score)>=floor));
    }

    // 5) MMR 去重（用块向量算相似度，避免同主题霸榜）
    const ridToIdx = new Map();
    for (let i = 0; i < idx.n; i++) ridToIdx.set(idx.ids[i], i);
    const sim = (a, b) => {
      const ia = ridToIdx.get(a);
      const ib = ridToIdx.get(b);
      if (ia === undefined || ib === undefined) return 0;
      let s = 0;
      const ba = ia * idx.dim;
      const bb = ib * idx.dim;
      for (let d = 0; d < idx.dim; d++) s += idx.mat[ba + d] * idx.mat[bb + d];
      return s;
    };

    cands.sort((a, b) => b.score - a.score);
    const picked = [];
    const pool = cands.slice();
    while (picked.length < k && pool.length) {
      let bestJ = 0;
      let bestVal = -Infinity;
      for (let j = 0; j < pool.length; j++) {
        const h = pool[j];
        if(groups.length===2){
          const projectQuota=Math.ceil(k*.7),globalQuota=k-projectQuota;
          const projectCount=picked.filter(p=>p.scope===selectedScope).length;
          const globalCount=picked.length-projectCount;
          const projectRemaining=pool.some(p=>p.scope===selectedScope);
          const globalRemaining=pool.some(p=>p.scope!==selectedScope);
          if(h.scope===selectedScope&&projectCount>=projectQuota&&globalRemaining&&globalCount<globalQuota)continue;
          if(h.scope!==selectedScope&&globalCount>=globalQuota&&projectRemaining&&projectCount<projectQuota)continue;
        }
        let maxSim = 0;
        for (const p of picked) maxSim = Math.max(maxSim, sim(h.rid, p.rid));
        const val = R.mmr_lambda * h.score - (1 - R.mmr_lambda) * maxSim;
        if (val > bestVal) {
          bestVal = val;
          bestJ = j;
        }
      }
      picked.push(pool.splice(bestJ, 1)[0]);
    }

    // MMR 只负责「选谁」，展示顺序仍按相关度单调递减，便于人工判读
    picked.sort((a, b) => b.score - a.score);
    const hits = picked.map(({ rid, ...rest }) => rest);
    const ms = Date.now() - t0;
    stats.searches++;
    stats.totalMs += ms;
    stats.lastAt = new Date().toISOString();
    stats.lastHits = hits.length;
    stats.lastQuery = String(query).slice(0, 120);
    dumpStats();
    return { hits, ms, candidates: all.size, docs: best.size, terms: termList, mode:useVector?"hybrid":"keyword",degraded };
  });
}
