# 从解压到第一条回复（QQ OneBot v11 接入指南）

在 Windows 上可先按 [首页](../README.md) 双击 `install.cmd`，或在项目根目录运行 `py -3.13 install.py --configure`（Linux/macOS 可用 `python3 install.py --configure` 或直接使用 Docker Compose）。以下步骤不需要任何第三方预置账号。

安装向导会询问主人 QQ、机器人 QQ、模型后端、必需的模型名和密钥。输入密钥时终端不回显，输完回车即可。协议端未启用令牌或签名时直接回车跳过，之后随时可在 `.env` 或 Web 控制台（`xinghui console`）中修改。已有两个账号时向导会保留全部原配置。

<a id="qq"></a>
## QQ 与 OneBot v11 配置步骤

本项目负责接收 OneBot v11 事件、执行插件与记忆管理、调用模型并回发消息。你需要自行准备获准使用的 OneBot v11 协议端（以 [NapCatQQ](https://github.com/NapNeko/NapCatQQ) 为例，任何兼容 [OneBot 11 HTTP API](https://github.com/botuniverse/onebot-11/blob/master/communication/http.md) 与 [HTTP POST 上报](https://github.com/botuniverse/onebot-11/blob/master/communication/http-post.md) 的客户端均可）。

1. **登录机器人账号**：启动协议端并用机器人自己的 QQ 号扫码登录，确认已在线的账号等于 `active_brain.json` 中的 `bot_qq`。`owner_qq` 填写你日常用于私聊机器人的另一个 QQ 号，确保双方互为好友可私聊。
2. **新增 HTTP 服务端（HTTP Server）**：主机填 `127.0.0.1`，端口填 `3000`，消息格式选数组（Array），启用并保存。对应项目配置 `onebot_api: "http://127.0.0.1:3000"`。如设置了 Access Token，将同一值填入 `.env` 的 `ONEBOT_ACCESS_TOKEN`（不加 `Bearer ` 前缀）。
3. **新增 HTTP 客户端上报（HTTP Client / HTTP POST）**：目标 URL 填 `http://127.0.0.1:8080/`，启用消息与撤回通知（`message` / `notice`）上报，消息格式选数组，保存。`8080` 对应 `qq_webhook_port`。建议启用 `X-Signature` HMAC 签名并将密钥同步填到 `.env` 的 `ONEBOT_WEBHOOK_SECRET`。
4. **本地体检**：网关启动前运行下方两条命令。`check` 仅做离线配置和核心导入验证；`doctor` 会连接本机 OneBot 与模型列表接口核对登录账号、在线状态、模型可用性与端口占用，不会调用模型生成或发送任何真实消息。

```powershell
.\.venv\Scripts\python.exe xinghui_cli.py check
.\.venv\Scripts\python.exe xinghui_cli.py doctor
```

5. **启动与验收**：双击 `start.cmd` 或运行 `.\.venv\Scripts\python.exe xinghui_cli.py run`。看到监听地址后，用主人 QQ 给机器人发一句「你好」，收到回复即联调成功。按 `Ctrl+C` 停止。

## 可选：零配置 Web 控制台

如果不习惯手动编辑 JSON 和 `.env`，可以运行：

```powershell
.\.venv\Scripts\python.exe xinghui_cli.py console
```

浏览器打开 `http://127.0.0.1:8109/` 即可在暗色界面中编辑账号、人设、功能开关（插件 / Memory V2 / FTS5 归档）、单向写入 `.env` 密钥，并可视化管理 Memory V2 总览与防诈尸墓碑。

## 常见问题排查

| 遇到的情况 | 排查位置 |
|---|---|
| 找不到 Python 或缺少 pip | 安装带 pip 与 venv 的 Python 3.11–3.14 后重开终端；Windows 双击前请先完整解压 ZIP |
| OneBot 连接失败或返回 HTML | 确认 HTTP Server 已启用并核对端口，勿误填成协议端 WebUI 管理面板端口（如 6099） |
| OneBot 返回 401 / 403 或签名校验失败 | 核对 `ONEBOT_ACCESS_TOKEN`（调用发消息用）与 `ONEBOT_WEBHOOK_SECRET`（校验上报签名用），改完 `.env` 需重启网关 |
| 端口已占用 | 检查是否重复启动了网关；更换端口时需同时修改协议端与 `active_brain.json` |
| 模型列表报错或找不到模型 | 核对对应供应商的 `*_BASE_URL`、`*_API_KEY`、`*_MODEL`；部分第三方兼容接口未实现 `/models`，可直接启动后用一次真实私聊验证 |
| 服务均正常但私聊/群聊无回复 | 核对 HTTP POST 上报地址与白名单（群聊需先填入 `allowed_groups` 且在群内 `@机器人` 或命中 `aliases`） |
