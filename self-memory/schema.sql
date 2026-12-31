-- self-memory schema v1
-- 设计目标：一条记忆 = 一条真实记忆文件；id 用 viking:// URI 保证与旧系统可对照。

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS docs (
  id           TEXT PRIMARY KEY,        -- viking://user/default/memories/events/2026/10/26/xxx.md
  kind         TEXT NOT NULL,           -- events | preferences | entities | system
  subtype      TEXT,                    -- category / topic / goal，便于分面
  title        TEXT,
  summary      TEXT,                    -- 摘要（events 的 # Summary / 首段）
  body         TEXT NOT NULL,           -- 完整原文（markdown）
  source_path  TEXT NOT NULL,           -- 相对 data/viking 的路径，便于回溯
  created_at   TEXT,                    -- YYYY-MM-DD（events 从目录取，其它取 mtime）
  mtime        REAL,
  n_chars      INTEGER,
  fields_json  TEXT,                    -- 原文 <!-- MEMORY_FIELDS {...} --> 的内容
  has_privacy  INTEGER DEFAULT 0,       -- 含 {{ov_privacy:...}} 占位符
  importance INTEGER,
  tags TEXT,
  provenance TEXT,
  memory_layer TEXT NOT NULL DEFAULT 'project',
  scope TEXT NOT NULL DEFAULT 'global',
  scope_known INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active',
  expires_at TEXT,
  source_ref TEXT NOT NULL DEFAULT '',
  revision INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_docs_kind ON docs(kind);
CREATE INDEX IF NOT EXISTS idx_docs_created ON docs(created_at);

CREATE TABLE IF NOT EXISTS chunks (
  rowid    INTEGER PRIMARY KEY,
  doc_id   TEXT NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
  seq      INTEGER NOT NULL,
  text     TEXT NOT NULL,
  n_chars  INTEGER
);

CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);

CREATE TABLE IF NOT EXISTS vectors (
  chunk_rowid INTEGER PRIMARY KEY REFERENCES chunks(rowid) ON DELETE CASCADE,
  model       TEXT NOT NULL,
  dim         INTEGER NOT NULL,
  vec         BLOB NOT NULL             -- float32 little-endian
);

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

-- A receipt commits with its operation; replay never guesses an id by title.
CREATE TABLE IF NOT EXISTS write_receipts (
  op_id TEXT PRIMARY KEY,
  payload_hash TEXT NOT NULL,
  status TEXT NOT NULL,
  doc_id TEXT,
  detail TEXT,
  committed_at TEXT NOT NULL
);

-- 关键词检索：trigram 分词对中文子串友好（unicode61 会把整段中文当一词）
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
  text,
  content='chunks',
  content_rowid='rowid',
  tokenize='trigram'
);

-- 让 chunks 的增删自动同步到 fts
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO fts(rowid, text) VALUES (new.rowid, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO fts(fts, rowid, text) VALUES ('delete', old.rowid, old.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
  INSERT INTO fts(fts, rowid, text) VALUES ('delete', old.rowid, old.text);
  INSERT INTO fts(rowid, text) VALUES (new.rowid, new.text);
END;
