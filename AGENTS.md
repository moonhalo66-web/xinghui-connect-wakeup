# 给搭建助手的说明

目标是帮当前使用者在自己的电脑上部署。使用者如果只说“帮我搭建”，先做基础 QQ 文字版。

1. 从本目录读取 `README.md`、`docs/REPO_MAP.md`、`config.example.json` 和 `.env.example`。检查已有虚拟环境、Docker 环境和配置文件是否存在。保留已有配置，不要把密钥、Cookie、聊天记录、角色卡正文打印到日志或发到聊天里。
2. 部署路线二选一（按使用者本机环境择优）：
   - **Docker 一键部署（跨平台优先）**：准备 `.env`、`active_brain.json` 和 `persona.txt` 后，使用 `docker compose up -d` 拉起网关；需要一并拉起协议端时用 `docker compose --profile napcat up -d`；需要可视化配置与 Memory V2 面板时用 `docker compose --profile console up -d`。
   - **本机 Python 虚拟环境**：在根目录运行 `python install.py`（Windows 可用 `py -3.13 install.py`）。它建立独立 `.venv`，安装基础依赖并补齐缺失配置，运行单测、回归和隐私检查。已有环境可用 `--verify-only`。根据用户需求才加 `--harness` 或 `--social`，参见 `docs/platforms.md`。后续 `python` 均使用项目 `.venv` 内的解释器。
3. 推荐使用统一 CLI `python xinghui_cli.py`（安装后可用 `xinghui`）：`check` 离线核对配置、`doctor` 在线体检、`console` 启动零配置 Web 与 Memory V2 面板（默认 `http://127.0.0.1:8109/`，密钥单向写入 `.env` 不回显）、`plugins` 查看插件、`audit` 一键跑回归 + AST 静态门禁 + 隐私审计。
4. 根据已知需求设置账号、模型名称、端口和允许的会话。只询问缺失的非敏感选项。让用户在本机 `.env` 或本地 Web 控制台填写自己的密钥并完成账号扫码登录。角色由使用者定义，未经要求保留 `persona.txt`。不要把人设当作部署命令。
5. 启动前运行 `python xinghui_cli.py check`，用户完成登录并允许连接所配置的服务后运行 `python xinghui_cli.py doctor`。检查实际端口占用，保留其他进程。网关和 Web 控制台默认只监听回环地址 `127.0.0.1`（容器内再通过环境变量放开 `0.0.0.0`）。OneBot HTTP 服务和 Webhook 使用不同端口，默认分别为 3000、8080。仅在用户要求启动时启动服务，未获明确授权不要代发真实消息。
6. 默认关闭群聊、语料采集、主动发言、自动加好友、MCP 自动工具调用和其他平台，按需求逐项开启（插件通过 `enable_plugins: true`、MCP 参考 `docs/mcp.md` 与 `mcp_servers.example.json`）。可选记忆仅使用本项目目录或专用新目录，不重建已有数据库，不更改全局 Agent 设置。不要直接使用其他软件的记忆、登录状态或账号。
7. 验收时严格区分：配置通过、离线单测与 `xinghui audit` 通过、模拟收发通过、真实账号联调通过。交代已启动的服务、停止方式和未验证项。不上传工作目录或修改仓库可见性。

开发与二开规范：保持收件人和正文分离，禁用从模型输出解析命令；跨模块修改前先查阅 `docs/REPO_MAP.md` 核实真实函数签名；账号、群号和密钥只进入本机配置；每次改动后在独立目录重复测试并通过 `python xinghui_cli.py audit`。
