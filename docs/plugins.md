# 插件开发指南（Plugin API v1.0）

星辉网关提供无侵入的插件扩展机制，核心契约定义在 [`plugin_api.py`](../plugin_api.py)，加载与异常隔离由 [`plugin_manager.py`](../plugin_manager.py) 统一管理。

## 1. 启用插件系统

在 `active_brain.json` 中开启：

```json
{
  "enable_plugins": true,
  "enabled_plugins": []
}
```

或通过环境变量开启：

```bash
XINGHUI_ENABLE_PLUGINS=1
```

- `enabled_plugins` 留空数组 `[]` 时，自动加载 `plugins/` 目录下所有非 `_` 开头的 `.py` 插件文件。
- 填入插件名列表（如 `["builtin_ping"]`）时，仅白名单加载指定插件。
- 可通过 `XINGHUI_PLUGINS_DIR` 指定自定义插件目录；Docker 环境下直接挂载 `./plugins:/app/plugins:ro`。

## 2. 编写一个命令 / 钩子插件

在 `plugins/` 目录下新建一个 `.py` 文件，继承 `BasePlugin` 并声明 `meta = PluginMeta(...)`：

```python
from plugin_api import BasePlugin, MessageEvent, PluginContext, PluginMeta, PluginResult


class EchoPlugin(BasePlugin):
    meta = PluginMeta(
        name="echo",
        version="1.0.0",
        description="Zero-token /echo command",
        author="YourName",
        priority=50,
        commands=("echo",),
    )

    async def on_command(
        self,
        command: str,
        args: str,
        event: MessageEvent,
        ctx: PluginContext,
    ) -> PluginResult | None:
        if command == "echo":
            return PluginResult(handled=True, reply=args or "(empty)")
        return None
```

### 返回值语义（`PluginResult`）

| 字段 | 说明 |
|---|---|
| `handled=True` | 短路后续插件和模型推理；若 `reply` 非空则直接回复到原会话（0-Token 消耗） |
| `handled=False` + `modified_text` | 改写/清洗消息正文后继续透传给下游插件与模型后端 |
| `metadata` | 附带结构化元数据，便于多插件协作 |

## 3. 编写平台渠道插件（`ChannelPlugin`）

如需接入 Telegram、Discord、飞书或自定义 Webhook 平台，继承 `ChannelPlugin` 实现 `start()`、`stop()`、`send_message()` 三个抽象方法。完整参考见 [`plugins/examples/webhook_channel_example.py`](../plugins/examples/webhook_channel_example.py)。

## 4. 安全与隔离边界

- **异常隔离**：任何插件在 `on_load` / `on_command` / `on_message` / `on_unload` 中抛出异常都会被 `PluginManager` 捕获并记录日志，不会拖垮主网关或其他插件。
- **最小权限上下文**：`PluginContext` 仅暴露 `mode`、`bot_name`、`owner_qq`、插件独立数据目录 `ctx.plugin_data_dir(name)` 与日志方法，不向插件传递模型 API 密钥或协议端令牌。
- **健康探针可见**：网关 `GET /health` 会返回当前已加载插件名称列表，方便 Docker 健康检查与排障。
