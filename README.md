# XingHui · 轻量可控的 AI 消息网关与记忆框架 (v2.0)

**简体中文** | [English](README.en.md)

[![CI](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/ci.yml/badge.svg)](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/ci.yml)
[![Release](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/release.yml/badge.svg)](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/release.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

`xinghui-connect-wakeup` v2.0 是一个**收敛、轻量可控、隐私优先**的 QQ OneBot v11 AI 网关框架，仅依赖 **4 个纯 Python 运行时包**（`aiohttp`、`requests`、`python-dotenv`、`filelock`），内置：

- **异步 OneBot v11 网关与可靠队列**：HMAC `X-Signature` 校验、群/私聊严格白名单、SQLite WAL 持久化防丢队列、防抖合并追发、仅对模型推理超时重试、撤回消息实时中断与抹除。
- **多模型后端 + 标准 MCP 工具闭环**：支持 DeepSeek、通义千问 (Qwen)、Claude (Anthropic)、OpenAI 兼容接口与本地 Ollama，支持通过标准 MCP JSON-RPC 2.0（HTTP / stdio）挂载外部工具。
- **两层原生本地记忆（零 Node.js 依赖）**：
  - **Layer 1 (`memory_v2.py`)**：常驻核心总览（`<=8.5 KB` 硬预算）、双语 2-gram Rollout 检索、冲突自动解决、防诈尸墓碑表、自动密钥脱敏、快照回滚、审计日志与物理隔离的多 Vault。
  - **Layer 2 (`chat_archive.py`)**：按路由隔离的 SQLite WAL + FTS5 trigram 原始会话归档，支持上下文窗口展开与撤回实时抹除（`[已撤回]`）。
- **插件架构（Plugin API v1.0）**：`plugins/` 自动发现、优先级链式钩子、斜杠命令路由、异常自动隔离，附带 `ChannelPlugin` 渠道扩展契约。
- **单一零配置 Web 控制台 + 统一 CLI (`xinghui`) + Docker 一键部署 + 4 重工程门禁 CI**。

## 架构总览

```mermaid
flowchart LR
    OB["OneBot v11 / NapCat"] -->|HTTP Webhook| HTTP["gateway/http_app.py\n(GET /health, POST /)"]
    HTTP --> PROTO["gateway/protocol.py\n(HMAC 签名 + 白名单门禁)"]
    PROTO --> PLUG["gateway/plugins_hook.py\n(Plugin API v1.0 · 命令/钩子隔离)"]
    PLUG -->|0-Token 直接回复| SEND["OneBot /send_msg\n(safety_guard 出口脱敏)"]
    PLUG -->|透传/改写正文| QUEUE["gateway_queue.py\n(SQLite WAL 队列 + 撤回中断)"]
    QUEUE --> BRAIN["openai_brain_adapter.py\n(DeepSeek / Qwen / Claude / OpenAI / Ollama / MCP)"]
    BRAIN <--> MEM["两层原生本地记忆\nLayer 1: memory_v2.py\nLayer 2: chat_archive.py (FTS5)"]
    BRAIN --> SEND
```

## 统一 CLI 速查

可直接运行 `python xinghui_cli.py <command>`，或在 `pip install -e .` 后直接使用 `xinghui <command>`：

| 命令 | 作用 |
|---|---|
| `xinghui version` | 查看版本号、Python 与 Plugin API 版本 |
| `xinghui configure` | 交互式配置 QQ 号、模型后端与 `.env` 密钥 |
| `xinghui check` / `xinghui doctor` | 离线校验配置 / 在线核对 OneBot、模型与端口 |
| `xinghui run` | 启动 QQ OneBot v11 异步网关 |
| `xinghui console` | 启动零配置 Web 向导与 Memory V2 可视化面板（默认 `127.0.0.1:8109`） |
| `xinghui plugins` | 列出已发现插件、优先级与斜杠命令 |
| `xinghui memory [show\|note\|forget\|correct\|search\|snapshots\|rollback]` | 管理 Layer-1 Memory V2 总览、墓碑与快照 |
| `xinghui archive [describe\|search\|window]` | 统计与检索 Layer-2 SQLite FTS5 会话归档 |
| `xinghui audit` | 一键运行回归检查、25 模块 AST 静态门禁与隐私审计 |
| `xinghui map` | 生成全核心模块 AST 签名速览图（`docs/REPO_MAP.md`） |

## 快速开始

### 方式一：Docker 一键拉起（跨平台推荐）

```bash
cp .env.example .env
cp config.example.json active_brain.json
cp persona.example.txt persona.txt
# 1) 在 .env 填入所选模型的 API Key
# 2) 在 active_brain.json 填入 owner_qq 和 bot_qq（数字，不要加引号）

# 仅拉起星辉网关（连接宿主机已运行的 NapCat / OneBot）
docker compose up -d

# 或全栈拉起（网关 + NapCat OneBot v11 容器，记得在 .env 设 ONEBOT_API_URL=http://napcat:3000）
docker compose --profile napcat up -d

# 可选：拉起零配置 Web 向导与 Memory V2 可视化面板（先在 .env 设置 XINGHUI_CONSOLE_TOKEN；宿主机仅绑 127.0.0.1:8109）
docker compose --profile console up -d
```

### 方式二：本机 Python 虚拟环境（Windows / Linux / macOS）

支持 Python 3.11–3.14（推荐 3.13）。Windows 用户可直接双击 `install.cmd`，或手动运行：

```powershell
py -3.13 install.py
.\.venv\Scripts\python.exe xinghui_cli.py configure
.\.venv\Scripts\python.exe xinghui_cli.py check
.\.venv\Scripts\python.exe xinghui_cli.py doctor
.\.venv\Scripts\python.exe xinghui_cli.py run
```

> 后续可随时运行 `py -3.13 install.py --verify-only` 做完整离线验收（单元测试 + 回归 + AST 门禁 + 隐私审计），不会登录账号或发送真实消息。

### 交给你的 AI 搭建

下载源码并解压后，让能在本地执行命令的 AI 打开仓库目录并发送：

> 请按仓库里的 AGENTS.md 和 README.md 在独立虚拟环境部署 XingHui v2.0。先运行离线测试与 `xinghui audit`，再帮我配置自己的模型、QQ 号和 OneBot。密钥由我填在本机，不要在聊天中索取或打印。先只开主人私聊，不自动加群、不发测试消息。完成时告诉我哪些已在本地验证，哪些仍需实测。

## 模型后端配置

每个供应商拥有完全独立的环境变量命名空间，严禁跨供应商回退密钥：

| `brain_backend` | 必填环境变量 | 默认地址 / 模型说明 |
|---|---|---|
| `deepseek` | `DEEPSEEK_API_KEY` | 默认 `deepseek-flash`，可用 `DEEPSEEK_MODEL` 覆盖 |
| `qwen` | `DASHSCOPE_API_KEY` | 默认百炼兼容接口与 `qwen-plus`，可用 `QWEN_MODEL` 覆盖 |
| `anthropic` | `ANTHROPIC_API_KEY`、`ANTHROPIC_MODEL` | Claude 原生 Messages API，`anthropic_backend.max_tokens` 默认 1024 |
| `openai` | `OPENAI_API_KEY`、`OPENAI_MODEL` | 默认 OpenAI；其他兼容服务可设 `OPENAI_BASE_URL`（不含 `/chat/completions`） |
| `ollama` | `OLLAMA_MODEL` | 仅限本机 `http://127.0.0.1:11434/v1`，无需密钥 |

> 切换后端：`python switch_brain.py <backend>`（恢复默认配置：`python switch_brain.py default`）。

## 按需开启的功能开关

模板 `config.example.json` 中所有 `enable_*` 开关默认均为 `false`，按需开启：

| 功能 | 开启方式 | 说明 |
|---|---|---|
| **插件系统 (Plugin API v1.0)** | `enable_plugins: true`（或 `XINGHUI_ENABLE_PLUGINS=1`） | 自动加载 `plugins/` 下插件，内置 `/ping`、`/plugins`、`/mcp`、主人专属 `/tool`。详见 [插件开发指南](docs/plugins.md) |
| **MCP 工具桥接** | 复制 `mcp_servers.example.json` 为 `mcp_servers.json` 并开插件；自动工具循环另设 `XINGHUI_ENABLE_MCP_TOOLS=1` | 兼容标准 MCP JSON-RPC 2.0（HTTP & stdio）。详见 [MCP 接入指南](docs/mcp.md) |
| **Layer-1 Memory V2 长期记忆** | `enable_memory: true` | 无需 Node.js。主人私聊发「记住：内容」直接写入内置 Memory V2 并在私聊系统提示中自动注入；支持 Web 面板与 CLI 管理；如需外接本地 HTTP 记忆桥可另设 `SELF_MEMORY_API` |
| **Layer-2 SQLite FTS5 会话归档** | `enable_archive: true` | 按路由隔离落盘到 `data/chat_archive.db`，落盘前自动脱敏密钥；收到撤回通知时实时抹除为 `[已撤回]` 并同步从 FTS 索引清除 |
| **零配置 Web 控制台** | `xinghui console`（或 `docker compose --profile console up -d`） | 默认仅监听 `127.0.0.1:8109`；密钥单向写入 `.env` 不回显，带同源 CSRF 校验，监听非本机地址或 Docker 启动时强制要求 `XINGHUI_CONSOLE_TOKEN` |

## 安全边界与工程质量门禁

- **收件人与内容严格隔离**：回复目标只从已鉴权的 OneBot 事件提取，绝不从模型输出或聊天历史解析收件人；对外出口经 `safety_guard.py` 自动过滤密钥、硬件参数、内部脚本名与 PII；入站提供 `sanitize_untrusted_input` 防间接提示词注入。
- **全核心 25 模块零循环依赖**：`python scripts/static_gate.py` 对仓库全部 25 个核心 Python 模块执行 AST 语法、DAG 依赖环与事件循环防误用静态扫描，保持 **0 环、0 告警**。
- **自动化 CI 与隐私防泄露审计**：每次提交在 Ubuntu (Python 3.11/3.12/3.13) 与 Windows (Python 3.13) 上运行 AST 静态门禁、全量离线单测与集成测试、核心不变量回归检查、隐私审计（`scripts/privacy_audit.py`）与 Docker 镜像冒烟构建。详见 [SECURITY.md](SECURITY.md)、[CONTRIBUTING.md](CONTRIBUTING.md) 与 [docs/platforms.md](docs/platforms.md)。

项目采用 [MIT License](LICENSE)。
