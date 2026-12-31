> **2026-11-09 最新接入**：自动检索、可靠记忆指令、事务事件流、会话信箱、统一 MCP 提交、关键词降级及完整归档已实现。以 [本轮说明](docs/2026-11-09-自动查记通.md) 为准；旧章节的工具数量、真源定义和“仅排队”状态属于历史记录。

# self-memory 接口契约（谁都能接）

> **2026-11-01 接口增补**：分层、项目范围、临时到期、待核实审核、版本纠错恢复和本地选择性自动沉淀已上线。详见 [2026-11-01 接口增补](docs/2026-11-01-记忆分层与自动沉淀.md)，对应旧章节的历史状态以此增补为准。旧 MCP / DSH 插件需重连或重载加载新模块；REST 自动沉淀已启用。


> 📘 **权威说明在 [`docs/记忆系统手册.md`](docs/记忆系统手册.md)**。
> 本文保留为"对外接口契约"：§2–3 的格式与 schema 仍然准确；
> §4.3 与 §6 里的「未实现」是历史状态 —— 现在 REST / MCP / 写入 / 回收站都已上线。

这份文档是给**别的 AI、别的工具、别的模型**看的。它规定：数据长什么样、怎么读、怎么写。
不依赖任何厂商、任何 SDK、任何编程语言。

---

## 一句话

> **真源是可读的 markdown，SQLite 只是索引。**
> 你可以只读 markdown，也可以只读 SQLite，也可以走 MCP / HTTP 服务——三条路等价。

---

## 1. 数据在哪

| 载体 | 路径 | 用途 |
|---|---|---|
| 主库（索引 + 原文） | `self-memory/selfmem.db` | 程序读写 |
| 文本导出（真源镜像） | `self-memory/export/**\*.md` | 任何工具读取、git 版本化、迁移 |
| 导出总索引 | `self-memory/export/INDEX.md` | 人和 LLM 快速浏览 |

`selfmem.db` 是标准 SQLite 3，无扩展、无加密、无私有格式。

---

## 2. 导出的 markdown 格式

每个文件带 YAML frontmatter，正文是给人看的 markdown：

```markdown
---
id: "viking://user/default/memories/preferences/用户/说话风格.md"
kind: "preferences"
subtype: "用户"                  # 可选，entities 的分类 / preferences 的 topic
title: "说话风格"
created: "2026-10-29"
chars: 42
importance: 5                    # 可选，1-5；写入时带
fields: ["topic", "user"]        # 可选，原始字段名
source_path: "default/user/default/memories/preferences/用户/说话风格.md"
---

# 说话风格

> 用户希望助手语气可爱活泼，可参考 B 站大肥鱼的风格。

（正文）
```

**约定**：`id` 全局唯一且稳定；`kind` 只有 `events` / `preferences` / `entities` / `system` 四种。

---

## 3. SQLite schema

```sql
docs(id PK, kind, subtype, title, summary, body, source_path,
     created_at, mtime, n_chars, fields_json, has_privacy)

chunks(rowid PK, doc_id → docs.id, seq, text, n_chars)

vectors(chunk_rowid PK → chunks.rowid, model, dim, vec BLOB)   -- float32 小端

fts USING fts5(text, content='chunks', content_rowid='rowid', tokenize='trigram')

meta(key PK, value)
```

要点：

- `vectors.vec` 是 **little-endian float32** 数组，长度 = `dim`（当前 1024）
- 向量模型是 `bge-m3`；换模型必须整库重建
- `fts` 是 **trigram** 分词器：中文子串能查，但**少于 3 字的词查不到**（这是 SQLite 的限制，不是设计缺陷）
- 删 `docs` 会级联删 `chunks` 和 `vectors`

---

## 4. 三种读法（任选其一）

### 4.1 只读 markdown（最简单，零依赖）

```
读 self-memory/export/INDEX.md
选一个链接
读那个 .md 文件
```

不需要任何库。python / node / powershell / 甚至记事本都行。

### 4.2 只读 SQLite（结构化查询）

```python
import sqlite3
con = sqlite3.connect(r"self-memory/selfmem.db")
con.row_factory = sqlite3.Row
for r in con.execute(
    "SELECT id,title,summary FROM docs WHERE kind='preferences' ORDER BY created_at DESC LIMIT 10"):
    print(r["title"], "|", r["summary"])
```

关键词检索（注意 ≥3 字）：

```sql
SELECT c.doc_id, c.text FROM fts f JOIN chunks c ON c.rowid=f.rowid
WHERE f MATCH '"OpenViking"' ORDER BY bm25(f) LIMIT 10;
```

### 4.3 走服务（HTTP / MCP，待实现）

> 状态：**P3，尚未实现**。下面的形状是设计契约，不是现状。

```
GET  /health
POST /search        {"query":"...","k":5,"kind":"preferences"}  → {hits:[{id,title,score,snippet}]}
GET  /doc/{id}                                  → {id,kind,title,summary,body}
POST /inbox         {"op":"ADD",...}            → 写入收件箱，经校验后入库
```

MCP 工具集（计划）：`search` / `read` / `remember` / `forget` / `stats`。

---

## 5. 中立的五条硬规矩

| # | 规矩 | 落实情况 |
|---|---|---|
| 1 | 数据用 markdown + JSON，不用私有二进制 | ✅ `export.py` 已可全量导出 |
| 2 | 接口用 MCP / REST 标准 | ⏳ P3 |
| 3 | 读记忆不依赖任何厂商 API | ✅ 纯本地，断网可读 |
| 4 | 记忆内容里不写"由某模型提炼"，provenance 只放元数据 | ✅ 待随写入链路落实 |
| 5 | 单文件可拷走 + 一键导出 | ✅ `selfmem.db` + `export.py` |

---

## 6. 当前边界（诚实）

| 项 | 状态 |
|---|---|
| 写入链路（ops → SQLite） | ❌ 未实现 |
| HTTP / MCP 服务 | ❌ 未实现（P3） |
| 多机同步 | ❌ 未实现 |
| 权限/多用户 | ❌ 未实现，当前是单机单用户 |
| 中文 2 字词检索 | ⚠️ trigram 限制，查不到 |
| 隐私占位符 `{{ov_privacy:...}}` | ⚠️ 原样保留，未解析 |