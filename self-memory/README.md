# 可选本地记忆

基础 QQ 文字版可不安装此模块。这里的命令均在仓库根目录执行，`python` 指项目虚拟环境的解释器。

## 安装和验证

安装 Node.js 24+。检索与去重使用本地 Ollama 的 `bge-m3` 向量模型，先确保本地服务可用并准备该模型。MCP 握手与空库统计不需要向量服务。

```powershell
node --version
ollama pull bge-m3
python setup_local.py memory-init
python setup_local.py memory-server
```

`memory-init` 只给全新库建表，发现已有数据库会保留它。不要使用旧脚本的重建参数。打开 [记忆星图](http://127.0.0.1:19335/) 或 [健康检查](http://127.0.0.1:19335/health)。另开终端，在 active_brain.json 设置 `enable_memory` 为 true 后重启 QQ 网关。

用主人账号私聊发送「记住：我喜欢蓝色的纸飞机」。保存成功后另发一条相关问题测试。每条记忆按机器人和路由隔离，私聊不会自动向群聊开放。此发行版默认不抓取其他 AI 的会话，不同步全局人设。相似度检索有误差，写入以实际回执为准。

## 使用自己的客户端

MCP 客户端的命令填虚拟环境的 Python 绝对路径，参数依次填项目里 `setup_local.py` 的绝对路径和 `mcp`。以 stdio 连接。需要 HTTP 服务的写入、事件和版本操作请同时保留 memory-server 运行。

| 可选变量 | 默认值或作用 |
|---|---|
| SELF_MEMORY_ROOT | 项目内 self-memory 目录。使用外部目录时选择本应用专用目录 |
| SELF_MEMORY_API | http://127.0.0.1:19335 |
| SELF_MEMORY_TOKEN | 可选写操作令牌。启用后无令牌网页只能使用读取功能 |
| SELF_MEMORY_OLLAMA_URL | http://127.0.0.1:11434/v1/embeddings |

本机记忆服务只适合可信的单用户环境，不要转发到公网。运行数据包括 selfmem.db、shadow/、personas/ 和 export/，都应保留在本地。关闭服务后再备份数据库及相关日志。

运行 `python -m unittest discover -s tests -p test_memory.py -v` 会在全新临时目录启动本机 Node 服务，使用模拟向量测试保存、检索、私聊与群聊隔离和 MCP 读取。
