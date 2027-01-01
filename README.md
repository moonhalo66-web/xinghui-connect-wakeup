# XingHui · 平台接入与唤醒

**简体中文** | [English](README.en.md)

[![CI](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/ci.yml/badge.svg)](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/ci.yml)
[![Release](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/release.yml/badge.svg)](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/release.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

跨平台 AI 网关与多通道唤醒框架：支持 **Docker 一键拉起**、**模块化 `gateway/` 核心**、**插件接口扩展（Plugin API v1.0）**、**统一 CLI（`xinghui`）**、**Memory V2 长期记忆** 与 **CI 自动化测试/隐私门禁发版**。**先跑通 QQ 私聊**，再按需要加群聊、插件、长期记忆、提醒或本地 Agent。你可以自由改名字、人设和说话风格。

## 架构总览

```mermaid
flowchart LR
    OB["OneBot v11 / NapCat / 外部渠道"] -->|HTTP Webhook| HTTP["gateway/http_app.py\n(GET /health, POST /)"]
    HTTP --> PROTO["gateway/protocol.py\n(HMAC 签名 + 白名单门禁)"]
    PROTO --> PLUG["gateway/plugins_hook.py\n(Plugin API v1.0 · 命令/钩子/异常隔离)"]
    PLUG -->|0-Token 直接回复| SEND["OneBot / ChannelPlugin 回发"]
    PLUG -->|透传/改写正文| QUEUE["gateway_queue / 聚合调度"]
    QUEUE --> BRAIN["模型后端\n(DeepSeek / Qwen / Claude / OpenAI / Ollama / Local Agent)"]
    BRAIN <--> MEM["Memory V2 / Self-Memory"]
    BRAIN --> SEND
```

## 统一 CLI 速查

可直接运行 `python xinghui_cli.py <command>`，或在 `pip install -e .` 后直接使用 `xinghui <command>`：

| 命令 | 作用 |
|---|---|
| `xinghui version` | 查看版本号、Python 与 Plugin API 版本 |
| `xinghui configure` | 交互式配置账号、QQ 号与模型后端 |
| `xinghui check` / `xinghui doctor` | 离线校验配置与在线连通性体检 |
| `xinghui run` | 启动 QQ OneBot v11 网关服务 |
| `xinghui console` | 启动零配置 Web 向导与 Memory V2 可视化记忆面板（默认 `127.0.0.1:8109`） |
| `xinghui plugins` | 列出已发现插件、优先级与斜杠命令 |
| `xinghui memory [show\|note\|search]` | 管理 Memory V2 常驻总览与墓碑防诈尸 |
| `xinghui audit` | 一键运行回归检查与隐私防泄露门禁 |

## Docker 一键拉起（跨平台推荐）

无需手动配置 Python 环境或双端口，一条命令即可运行网关并自带 `/health` 健康探针：

```bash
cp .env.example .env
cp config.example.json active_brain.json
cp persona.example.txt persona.txt
# 编辑 .env（填入模型 API Key）与 active_brain.json（填入 owner_qq / bot_qq）

# 1) 仅拉起星辉网关（连接宿主机已运行的 NapCat / OneBot）
docker compose up -d

# 2) 全栈一键拉起（网关 + NapCat OneBot v11 容器，记得在 .env 设 ONEBOT_API_URL=http://napcat:3000）
docker compose --profile napcat up -d

# 3) 可选：拉起零配置 Web 控制台与 Memory V2 可视化记忆面板（默认 http://127.0.0.1:8109）
docker compose --profile console up -d

# 4) 可选：同时拉起星辉小屋 Web 面板（默认 8108 端口）
docker compose --profile house up -d
```

> 说明：如需使用本机桌面 IDE（如 Antigravity）桥接模式，可将容器作为网关层并通过 `host.docker.internal` 桥接宿主机，或直接在宿主机运行。

## Windows 快速安装

1. 安装 [Python 3.13](https://www.python.org/downloads/windows/)，[下载源码 ZIP](https://github.com/moonhalo66-web/xinghui-connect-wakeup/archive/refs/heads/main.zip) 并全部解压到可写目录。
2. 双击 `install.cmd`。它建立项目独立环境、安装依赖、补齐本地文件、运行离线测试和检查，再引导你设置两个不同的 QQ 号与模型。密钥在本机输入，不回显。已有两个账号时保留原配置。
3. 按 [登录与接线指南](docs/platforms.md#qq) 登录你有权使用的 OneBot v11 协议端并核对两个端口。运行指南中的 `doctor` 检查，再双击 `start.cmd`，用主人账号发第一条私聊。停止时按 Ctrl+C。

准备两个不同的 QQ 账号、可用的协议端和模型服务。安装器不会替你登录、安装 QQ 协议端、申请密钥或发送消息。基础版不需要 Node、GPU 或本地 Agent。使用云模型可能产生费用。

## 交给你的 AI 搭建

下载源码并解压，让能在这台电脑上运行命令的 AI 打开解压目录，发送下面这段话。

> 请按仓库里的 AGENTS.md 和 README.md 在独立虚拟环境部署基础版。先运行离线测试，再帮我配置自己的模型、QQ 号和 OneBot。密钥由我填在本机，不要在聊天中索取或打印。保留已有配置。先只开主人私聊，不自动加群、不发测试消息、不启用其他平台。完成时告诉我哪些已在本地验证，哪些仍需登录或实测。

## 自己搭建

### 1. 准备环境

以下命令均在含本文件的目录打开 PowerShell 运行。支持 Python 3.11–3.14，建议 3.13。只有 `python` 命令时把 `py -3.13` 换成 `python`。已双击安装的可直接到第 3 步。

```powershell
py -3.13 install.py
.\.venv\Scripts\python.exe setup_local.py configure
```

第一行可无人值守运行，第二行是可选的本机向导。首次安装需联网下载依赖。后续运行 `py -3.13 install.py --verify-only` 可离线复查依赖、单元测试、回归及隐私规则。未安装 Node.js 24+ 或可选 Harness SDK 时，对应集成测试会跳过。升级时先备份本地配置和数据，保留原文件，不从别的机器复制 `.venv`。

### 2. 填自己的账号与模型

向导以外的选项或后续修改，使用 UTF-8 文本编辑器打开根目录的三个本地文件。Windows 上注意不要把 `.env` 保存为 `.env.txt`。

| 文件 | 要改什么 |
|---|---|
| `active_brain.json` | 把 `owner_qq` 填成你的 QQ 数字，`bot_qq` 填成另一个用于登录机器人的 QQ 数字。两项都不要引号。设定 `brain_backend` |
| `.env` | 只填所选供应商的那组值，去掉对应行开头的 `#`。不需要的项留空 |
| `persona.txt` | 自由写角色、语气和边界。网关的群内唤醒词另由 `aliases` 数组设置，例如 `["小助", "小助手"]` |

| brain_backend | 必填环境变量 | 说明 |
|---|---|---|
| `deepseek` | `DEEPSEEK_API_KEY` | 默认 `deepseek-flash`。用 `DEEPSEEK_MODEL` 指定[其他可用型号](https://api-docs.deepseek.com/quick_start/pricing/) |
| `qwen` | `DASHSCOPE_API_KEY` | 默认百炼兼容接口和 `qwen-plus`。用 `QWEN_MODEL` 改模型 |
| `anthropic` | `ANTHROPIC_API_KEY`、`ANTHROPIC_MODEL` | Claude 原生 Messages 接口。可在 active_brain.json 的 `anthropic_backend.max_tokens` 设置最大输出长度，默认 1024 |
| `openai` | `OPENAI_API_KEY`、`OPENAI_MODEL` | 默认 OpenAI。其他兼容服务需填自己的 `OPENAI_BASE_URL`，地址含版本目录，不含 `/chat/completions` |
| `ollama` | `OLLAMA_MODEL` | 填本机已安装的模型名。服务默认在 `http://127.0.0.1:11434/v1`，无需密钥 |

使用确实在你账号中可用的模型名。每个供应商单独读取密钥。已有进程环境变量优先于 `.env`。旧版用户请移除旧 `openai_backend` 里的 DeepSeek 地址和旧 `BRAIN_BACKEND` 覆盖值。**不要把密钥发给部署助手或放进人设。**

### 3. 配置 QQ 协议端

按 [逐步登录和排错指南](docs/platforms.md#qq)，使用你自己获准使用的 [NapCatQQ](https://github.com/NapNeko/NapCatQQ) 或兼容 OneBot v11 的协议端，登录机器人账号，设置两条本机连接。

| 协议端配置 | 模板地址 | 方向 |
|---|---|---|
| HTTP 服务端 | `http://127.0.0.1:3000` | 机器人调用 OneBot 发消息。地址对应 `onebot_api` |
| HTTP 客户端上报 | `http://127.0.0.1:8080/` | 协议端向网关 POST 消息和撤回通知。端口对应 `qq_webhook_port` |

建议上报数组格式的消息。HTTP 服务端如启用访问令牌，填 `ONEBOT_ACCESS_TOKEN`。上报端如设置 OneBot 签名 secret，填同一值到 `ONEBOT_WEBHOOK_SECRET`。不要把控制接口或 Webhook 直接暴露到公网。

### 4. 检查并启动

```powershell
.\.venv\Scripts\python.exe setup_local.py check
.\.venv\Scripts\python.exe setup_local.py doctor
.\.venv\Scripts\python.exe xinghui_qq_bot.py
```

`check` 离线验证配置和导入。`doctor` 在启动前连接配置的服务，核对登录账号、模型列表和监听端口，不调用模型生成或发消息。部分模型不提供列表，详见指南。看到 Webhook 地址后，用你的主人账号私聊机器人。收到一条来自机器人的真实回复，才算本机联调成功。按 Ctrl+C 停止。改配置后重启进程。

- 想加群聊时，把允许的群号填入 `allowed_groups` 数字数组。基础版只响应群内 @ 机器人或包含 `aliases` 的文字。其他私聊账号由 `allowed_private` 控制。暂停群填入 `paused_groups`，在语料采集前过滤。
- 基础版会短暂合并追发，按会话保存最近的对话。模型超时或限流时最多重试三次，重启后继续处理有效待办。若平台送达状态不明，不自动重发。撤回只取消尚未发出的内容。
- 没有反应时，先核对机器人账号、两个端口和上报地址，再查白名单、签名、模型名称及服务状态。用 `python switch_brain.py` 查看有效后端，`python switch_brain.py default` 恢复配置文件选择。下文的 `python` 均指本虚拟环境解释器。

## 可选功能

| 需要什么 | 如何开启 | 需要知道的限制 |
|---|---|---|
| 完整版 | 将 `mode` 改为 `full`，仍启动 QQ 网关 | 使用原有聚合、群上下文、节律、消息存档和本地反射。部分本地能力依赖 Windows。文字模型不具备执行任意工具的能力 |
| 记忆与星图 | 按 [记忆安装说明](self-memory/README.md) 建库并运行服务，再开 `enable_memory` | 本地 Node.js 24+ 与向量服务。主人私聊发送「记住：内容」才触发显式记录 |
| Web 控制台与记忆面板 | 运行 `python xinghui_cli.py console`（或 `docker compose --profile console up -d`），访问 `http://127.0.0.1:8109/` | 可视化编辑配置、查看 Memory V2 常驻总览字节进度条、一键记/改/忘墓碑与查看插件/MCP 状态。密钥仅单向写入 `.env` 不回显，公网部署务必设置 `XINGHUI_CONSOLE_TOKEN` |
| MCP 工具桥接 | 复制 `mcp_servers.example.json` 为 `mcp_servers.json` 并启用 `enable_plugins: true`（自动调用工具另设 `XINGHUI_ENABLE_MCP_TOOLS=1`） | 兼容标准 MCP JSON-RPC 2.0（HTTP 与 stdio 双传输），支持 `/mcp`、主人专属 `/tool` 与 OpenAI 自动 Function Calling 闭环。详见 [MCP 接入指南](docs/mcp.md) |
| 插件系统（Plugin API v1.0） | 在 `active_brain.json` 设 `enable_plugins: true`（或环境变量 `XINGHUI_ENABLE_PLUGINS=1`），将插件放进 `plugins/` | 支持命令插件（如内置 `/ping`、`/plugins`、`/mcp`）、消息前后置钩子与 `ChannelPlugin` 平台适配器，单个插件异常自动隔离。详见 [插件开发指南](docs/plugins.md) |
| Memory V2 总览记忆 | 运行 `python memory_v2.py show` / `note` / `forget` / `correct` / `backfill` / `search` | 维护 `data/memories_v2/memory_summary.md`（<=8.5KB 常驻总览）、`rollout_summaries/` 与防诈尸墓碑表，主控换窗自动注入 |
| 日志异常哨兵 | 运行 `python log_sentinel.py --watch`（支持 `--once` / `--self-test` / `--status`） | 0-Token 增量监控核心日志，发现 Traceback 或高频接口异常时自动派单修复，内置冷却与熔断，无法自愈时经 `speak.py` 告警主人 |
| 星辉小屋 | 在新终端运行 `python xinghui_house_server.py`，打开 [本地小屋](http://127.0.0.1:8108/) | 不配置声音模型也能打开，语音、桌宠等面板可能显示离线 |
| 提醒与天气 | 新终端运行 `python reminder_daemon.py` | 早报需开 `enable_morning_briefing`。群天气需设置 `weather_group_id` 并允许该群。位置默认留空，不发起天气查询。实况可在 .env 填 `XINGHUI_WEATHER_STATION`，预报需填 `XINGHUI_WEATHER_LAT` 和 `XINGHUI_WEATHER_LON`。相应天气服务会收到站号或坐标，建议只填城市级位置 |
| 群语料与主动互动 | 完整版分别设置 `enable_group_learning`、`enable_proactive` | 默认关闭。先征得参与者同意。自动处理好友申请另由 `enable_friend_requests` 控制 |
| 看门狗 | 配置 `guardian_services` 后运行 `python xinghui_guardian.py`，与手动启动相同服务二选一 | 默认只拉起 `qq`。支持 `house`、`reminder`、`care`、`bilibili`、`douyin`。不接管外部 NapCat、记忆库和 GPU 服务，不按名称结束进程 |
| 日记与图片 | [本地摘要和图片检查](docs/platforms.md#local) 随基础包提供 | 摘要基于完整版的主人私聊归档，默认只在本地。发图前验证格式与完整性 |
| DeepSeek Harness | [安装内置文字桥](docs/platforms.md#harness)，运行 `py -3.13 install.py --harness`，配置密钥后 `python switch_brain.py harness` | 只处理主人 QQ 私聊文字，不授予文件或命令工具 |
| 外部任务桥 | 完整版，已有独立桥的用户设置 `DSH_BRIDGE_FILE` 后运行 `python switch_brain.py dsh` | 旧接法需要外部 `GET /health` 和 `POST /tasks`，任务受理不代表 QQ 送达 |
| Antigravity | 完整版，设置 `ANTIGRAVITY_AGENTAPI_EXE`、自己的 `master_conversation_id`，运行 `python switch_brain.py antigravity` | 需要匹配版本的本机 Agent 和已登录会话。原生 Agent 可能有本机操作权限，只接入可信账号 |
| B 站私信 | 按 [B 站登录指南](docs/platforms.md#bilibili) 安装 `--social`，填写双方 UID，运行 `python bilibili_manager.py --login` | 实验性。独立 Edge 窗口登录，仅本次运行有效。仅回复允许的私信，公开动作默认关闭 |
| 抖音私信 | `py -3.13 install.py --social`，配置 `enable_douyin`、`owner_douyin_name`、`owner_douyin_id`，首次设置 `douyin_show_login` 为 true。运行 `python douyin_manager.py` | 实验性，需本机 Edge 和自行登录。浏览器通过显示名选择联系人，配置的 ID 仅用于本地路由和称呼，无法核验对方身份。重名时请勿使用。没有陌生人自动回复。分发版移除了脚本执行接口，网页工具不复用私信登录状态 |

**范围说明**　仓库提供可运行的文字网关和扩展源码。第三方登录、模型账号、语音权重、浏览器环境和旧式外部任务桥需自行准备。仓库离线测试覆盖模拟收发与路由，无法替代你对真实服务的验证。

## Memory V2 离线基准实测（可复现 24 题）

随时运行 `python scripts/benchmark_memory_v2.py` 可复现以下对照结果（14 天 / 612 条合成跨会话语料，~97.8 KB 原文，4 维度 × 6 题）：

| 方案 | 隐式偏好保持 | 活跃项目召回 | 防诈尸严格度 | 长尾冷细节 | 总分 (24) | 上下文压缩率 | P50 延迟 |
|---|---:|---:|---:|---:|---:|---:|---:|
| **A. 无记忆（近 10 条滑窗）** | 0/6 (0.0%) | 0/6 (0.0%) | 3/6 (50.0%) | 0/6 (0.0%) | **3/24 (12.5%)** | 99.5% | 0.00 ms |
| **B. 强双语 2-gram 纯检索 RAG** | 3/6 (50.0%) | 6/6 (100.0%) | 0/6 (0.0%) | 6/6 (100.0%) | **15/24 (62.5%)** | 99.8% | 3.81 ms |
| **C. Memory V2（总览 + 双语 Rollout）** | 6/6 (100.0%) | 6/6 (100.0%) | 6/6 (100.0%) | 6/6 (100.0%) | **24/24 (100.0%)** | 98.0% | 6.04 ms |
| **D. Memory V2 完整双层融合 (`hybrid_recall`)** | 6/6 (100.0%) | 6/6 (100.0%) | 6/6 (100.0%) | 6/6 (100.0%) | **24/24 (100.0%)** | 97.7% | 10.92 ms |

> 注：本评测针对上下文检索与记忆系统层的确定性召回、防诈尸拦截和体积压缩比，非主观 LLM 打分。

## 数据与发布

`data/` 内含会话、重试队列、日志及可选平台的本机状态。使用云模型时，待回答文本、上下文和召回片段会发给所选服务。换模型不会迁移旧供应商的本地历史。换机器人建议使用独立目录。请勿将运行目录整体打包转发。

运行 `python scripts/regression_check.py` 和 `python scripts/privacy_audit.py` 做离线回归与当前文件检查。对打包产物运行 `python scripts/privacy_audit.py --archive release.zip` 可以检查 ZIP 中的全部文件，包括本地忽略项。检查只覆盖常见模式，不扫描 Git 历史，发布前仍需人工核对。

仓库已配置完整的 CI/CD 发版节奏（见 [`.github/workflows/ci.yml`](.github/workflows/ci.yml)、[`.github/workflows/release.yml`](.github/workflows/release.yml)、[`CHANGELOG.md`](CHANGELOG.md) 与 [`CONTRIBUTING.md`](CONTRIBUTING.md)）：
- 每次提交与 PR 自动在 Ubuntu/Windows 多 Python 版本下运行单测、回归检查、隐私审计门禁与 Docker 镜像冒烟构建。
- 推送语义化版本标签（如 `v1.3.0`）自动重新验收测试、对干净的 `git archive` 发行包做二次隐私审计、生成 SHA256 校验和并发布 GitHub Release 与 GHCR 容器镜像。安全漏洞与隐私边界详见 [SECURITY.md](SECURITY.md)。项目使用 [MIT 许可](LICENSE)。
