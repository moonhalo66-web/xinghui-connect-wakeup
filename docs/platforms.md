# 从解压到第一条回复

在 Windows 上先按 [首页](../README.md) 双击 `install.cmd`，或用 `py -3.13 install.py --configure`。所有命令都在解压后的项目根目录运行。以下步骤不需要作者的文件或登录状态。

安装向导会询问两个账号、模型后端、必需的模型名和密钥。输入密钥时屏幕没有星号，输完按回车即可。协议端未启用令牌或签名时，对相应提示直接回车。之后可以在 `.env` 更改。若要稍后配置，先运行 `py -3.13 install.py`，准备好后运行 `.\.venv\Scripts\python.exe setup_local.py configure`。沿用已有配置时请核对 [模板](../config.example.json) 中的新字段，向导不会重写两个账号都已填写的配置。

<a id="qq"></a>
## QQ 与 OneBot v11

该项目负责收事件和调用发送接口。你需要自行准备获准使用的协议端。以下以已有的 NapCatQQ 为例。请先自行确认软件来源、平台规则与账号权限。[原项目主页](https://github.com/NapNeko/NapCatQQ) 的可用性可能变化。请勿在来历不明的安装包或远程面板内登录。其他兼容端也可以，只要支持 [HTTP API](https://github.com/botuniverse/onebot-11/blob/master/communication/http.md) 和 [HTTP POST 上报](https://github.com/botuniverse/onebot-11/blob/master/communication/http-post.md)。

1. **登录机器人。** 启动协议端，按本机提示使用机器人自己的账号扫码或确认登录。检查已在线的账号等于 `active_brain.json` 的 `bot_qq`。`owner_qq` 填日常用于私聊机器人的另一个账号。确认双方可以私聊。
2. **打开本机面板。** 使用协议端控制台显示的本机 WebUI 地址，按提示进入网络配置。保持协议端运行。控制面板的端口和密码不填入本项目。
3. **新增 HTTP 服务端**（HTTP Server）。主机填 `127.0.0.1`，端口填 `3000`，消息格式选数组（Array），启用并保存。项目中 `onebot_api` 对应 `http://127.0.0.1:3000`。如设 Access Token，在项目 `.env` 的 `ONEBOT_ACCESS_TOKEN` 填相同的值，不加 Bearer 前缀。
4. **新增 HTTP 客户端**（HTTP Client / HTTP POST）。目标 URL 填 `http://127.0.0.1:8080/`，启用消息和撤回通知的上报，消息格式选数组，保存。`8080` 对应 `qq_webhook_port`。若协议端支持 OneBot 的 `X-Signature` 签名，建议启用，将签名密钥同步填到 `ONEBOT_WEBHOOK_SECRET`。普通上报 Token 和签名密钥用途不同。网关启动前上报可能显示连接失败。
5. **检查。** 保存后按协议端提示应用配置。在网关还没启动时运行下方两行。第一行只检查本地配置，第二行会连接已配置的接口，查询登录账号、在线状态、模型列表和可选记忆服务。它不会请求生成回复，也不会发送测试消息。

```powershell
.\.venv\Scripts\python.exe setup_local.py check
.\.venv\Scripts\python.exe setup_local.py doctor
```

6. **验收。** 双击 `start.cmd`，保持窗口开启。看到本机 Webhook 地址后，用主人账号私聊机器人一句「你好」。协议端应有上报记录，随后应收到一条回复。群聊和其他私聊默认关闭。按 Ctrl+C 停止网关，修改后重新启动。

| 遇到的情况 | 先看哪里 |
|---|---|
| 找不到 Python 或缺少 pip | 安装带 pip 和 venv 的 Python 3.13 后重新打开终端。双击前务必全部解压 |
| 依赖下载中断 | 检查网络或 pip 使用的包源，重新运行安装。不会清空原目录 |
| OneBot 连接失败或返回网页 | 确认 HTTP 服务端已启用，核对端口，避免填成管理面板的地址 |
| OneBot 401 / 403，或上报签名失败 | 前者核对服务端令牌，后者核对上报签名。修改 `.env` 后重启网关 |
| 端口已占用 | 先检查是否重复启动。要换端口时同时修改协议端和项目中相应的设置。保持两条连接仅限本机 |
| 模型列表不存在或找不到模型 | 核对服务地址、密钥和账号可用的名称。部分兼容服务不支持 `/models` 或隐藏别名，需用一次获准的真实对话确认。Harness 检查只验证本地组件 |
| 账号和模型正常却无回复 | 核对 HTTP POST 目标、上报类型、主人账号和签名，确认在向正确的机器人发消息。服务在线只能验证网关到协议端的方向 |

<a id="bilibili"></a>
## B 站私信（可选）

1. 在装有 Microsoft Edge 的电脑上运行 `py -3.13 install.py --social`。保留普通文字模型作为 `brain_backend`，例如 `deepseek`。需要 Harness 时只切换 QQ 后端。
2. 在各自的 B 站个人空间核对数字 UID。编辑 `active_brain.json` 的现有字段。把 `enable_bilibili` 改为 `true`，`bot_bilibili_id` 填机器人将登录的 UID，`owner_bilibili_id` 填可与它私聊的另一个 UID。不要填昵称。`allowed_bilibili` 是额外允许的数字 UID 数组，默认留空。保留 `enable_bilibili_public_actions` 为 `false`。
3. 首次建议只验证身份。运行下面的命令，在程序新开的独立 Edge 窗口里确认地址为 [B 站官网](https://www.bilibili.com/)，点击登录并自行完成扫码和验证。登录成功后回到终端按回车，程序核对 UID 后退出，不启动轮询。不要把 Cookie 或登录码交给搭建助手。

```powershell
.\.venv\Scripts\python.exe bilibili_manager.py --login --check-login
```

4. 准备开始收私信时运行下方命令。按相同步骤重新登录，成功后保持终端运行。独立窗口随验证流程关闭，程序只在本次运行中使用这次登录状态。可从允许的账号发一条私信验证。按 Ctrl+C 退出。

```powershell
.\.venv\Scripts\python.exe bilibili_manager.py --login
```

UID 不符会停止接入。登录失效时停止进程再执行 `--login`。不要同时启动看门狗中的 B 站服务。此功能使用 [Playwright 独立浏览器上下文](https://playwright.dev/python/docs/api/class-browsercontext)，无需复用日常浏览器资料。平台接口、验证要求和账号私信权限可能变化。

<a id="harness"></a>
## DeepSeek Harness 文字桥（可选）

已有基础配置时，在 `.env` 填自己的 `DEEPSEEK_API_KEY`。如需改模型，可设 `HARNESS_MODEL`。运行以下命令再重启 QQ 网关。

```powershell
py -3.13 install.py --harness
.\.venv\Scripts\python.exe switch_brain.py harness
.\.venv\Scripts\python.exe setup_local.py check
```

全新环境也可直接运行 `py -3.13 install.py --harness --configure`，向导选择 `harness`。内置桥由 [官方 Python SDK](https://github.com/deepseek-ai/deepseek-harness/blob/master/python/sdk/README.md) 启动运行时，使用固定预发布版本。包源须提供对应平台的运行时。此方式无需额外的桥插件或 `bridge.json`。只接受主人 QQ 私聊，在临时工作区生成文字，不向模型提供文件和命令工具。使用该服务会把提示词与对话上下文发送给供应商，可能产生费用。

运行 `.\.venv\Scripts\python.exe switch_brain.py default` 可以取消 QQ 的单独切换，回到 `brain_backend`。若配置文件本身选了 `harness`，请同时改回普通模型并配好对应密钥。旧版 `dsh` 仍用于自备的独立任务桥。

<a id="local"></a>
## 日记整理和发图检查

- 需要从聊天提取摘要时，先把 `mode` 改为 `full` 并重启，让网关产生归档。运行 `.\.venv\Scripts\python.exe diary_writer.py consolidate --date 2026-01-02`，把日期换成需要整理的本地日期。省略 `--date` 默认使用今天。结果见 `data/diary/digest_日期.json`。空白日没有摘要，`msg_count` 为零。命令非零退出表示失败。
- 项目内置关键词提取器，从主人自己的私聊发言里挑出偏好、决定和待办，跳过已标记撤回及命中敏感规则的片段。同一天重跑会刷新索引。它可能漏选或误选，请把摘要按私人记录保管。默认不向记忆服务提交。仅在已按 [记忆说明](../self-memory/README.md) 配好独立服务并希望同步时，同时打开 `enable_memory` 和 `enable_diary_sync`。摘要会进入该机器人对应的主人私聊分区，后续改写本地摘要不会删除已提交的历史。
- `speak.py` 在提交图片前用 Pillow 检查实际格式、大小、像素数和可解码性。空文件、文件损坏或超限会停止这次发送。该检查无法判断画面语义和内容是否适合公开。
