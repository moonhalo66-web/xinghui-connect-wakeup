# MCP（Model Context Protocol）工具桥接指南

星辉内置标准 MCP JSON-RPC 2.0 桥接层（[`mcp_bridge.py`](../mcp_bridge.py)）与开箱即用的 [`plugins/builtin_mcp.py`](../plugins/builtin_mcp.py)，支持将外部 MCP Server 的工具接入网关并导出为 OpenAI Function Calling Schema。

## 1. 配置 MCP Server

复制 `mcp_servers.example.json` 为 `mcp_servers.json`（已被 `.gitignore` 忽略），填入你想接入的 HTTP 或 stdio MCP 服务：

```json
{
  "mcpServers": {
    "notes_http": {
      "enabled": true,
      "transport": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "timeout_sec": 15
    }
  }
}
```

## 2. 内置命令与安全边界

开启 `enable_plugins: true` 后：
- `/mcp`：查看已配置的 MCP 服务、发现的工具列表与离线报错。
- `/mcp refresh`（仅主人）：重新向所有已启用服务发起 `tools/list` 刷新。
- `/tool <server__tool> {"arg": "value"}`（**仅主人允许**）：安全调用指定 MCP 工具并返回 JSON 结果。

所有 MCP 调用均内置超时保护与异常隔离，不会拖垮主网关。
