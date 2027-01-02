# XingHui · Lean, Privacy-First AI Messaging Gateway & Memory Framework (v2.0)

[简体中文](README.md) | **English**

[![CI](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/ci.yml/badge.svg)](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/ci.yml)
[![Release](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/release.yml/badge.svg)](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/release.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

`xinghui-connect-wakeup` v2.0 is a **converged, auditable, privacy-first** QQ OneBot v11 AI gateway powered by just **4 pure-Python runtime dependencies** (`aiohttp`, `requests`, `python-dotenv`, `filelock`):

- **Async OneBot v11 Gateway & Durable WAL Queue**: HMAC `X-Signature` verification, strict group/private allowlists, SQLite WAL job queue with follow-up coalescing, inference-only retries, and live message recall cancellation.
- **Multi-Provider LLM Adapter & MCP Tool Loop**: Isolated vendor namespaces for DeepSeek, Qwen, Anthropic Claude, OpenAI-compatible APIs, and local Ollama, plus standard MCP JSON-RPC 2.0 (HTTP & stdio) tool integration.
- **Native Two-Layer Local Memory (Zero Node.js Runtime)**:
  - **Layer 1 (`memory_v2.py`)**: Pinned summary (`<=8.5 KB`), bilingual 2-gram rollout search, conflict detection, anti-resurrection tombstones, secret redaction, snapshots/rollback, audit logs, and isolated multi-vaults.
  - **Layer 2 (`chat_archive.py`)**: Opt-in, route-isolated SQLite WAL + FTS5 trigram message archive with context-window expansion and live recall redaction (`[已撤回]`).
- **Plugin Architecture (Plugin API v1.0)**: Drop-in `plugins/` discovery, fault-isolated command/message hooks, and `ChannelPlugin` extension interface.
- **Single Zero-Config Web Console, Unified CLI (`xinghui`), One-Click Docker Compose, and 4-Gate CI**.

## Architecture Overview

```mermaid
flowchart LR
    OB["OneBot v11 / NapCat"] -->|HTTP Webhook| HTTP["gateway/http_app.py\n(GET /health, POST /)"]
    HTTP --> PROTO["gateway/protocol.py\n(HMAC Signature + Allowlist Guard)"]
    PROTO --> PLUG["gateway/plugins_hook.py\n(Plugin API v1.0 · Isolated Hooks & Commands)"]
    PLUG -->|0-Token Reply| SEND["OneBot /send_msg\n(safety_guard Outbound Redaction)"]
    PLUG -->|Pass / Rewrite| QUEUE["gateway_queue.py\n(SQLite WAL Queue + Recall Guard)"]
    QUEUE --> BRAIN["openai_brain_adapter.py\n(DeepSeek / Qwen / Claude / OpenAI / Ollama / MCP)"]
    BRAIN <--> MEM["Two-Layer Local Memory\nLayer 1: memory_v2.py\nLayer 2: chat_archive.py (FTS5)"]
    BRAIN --> SEND
```

## Quick Start (Docker One-Click)

```bash
cp .env.example .env
cp config.example.json active_brain.json
cp persona.example.txt persona.txt
# Fill your model API key in .env and owner_qq / bot_qq in active_brain.json

# 1) Gateway only (connect to host NapCat / OneBot)
docker compose up -d

# 2) Full containerized stack (Gateway + NapCat OneBot v11)
docker compose --profile napcat up -d

# 3) Zero-Config Web Setup & Memory V2 Visual Console (set XINGHUI_CONSOLE_TOKEN in .env first; bound to host 127.0.0.1:8109)
docker compose --profile console up -d
```

## Unified CLI

Run via `python xinghui_cli.py <command>` or install locally (`pip install -e .`) to use `xinghui`:

| Command | Description |
|---|---|
| `xinghui version` | Show package, Python, and Plugin API versions |
| `xinghui configure` | Interactive account & model setup wizard |
| `xinghui check` / `xinghui doctor` | Offline config validation and live connectivity diagnostics |
| `xinghui run` | Start the QQ OneBot v11 async gateway |
| `xinghui console` | Launch the Zero-Config Web & Memory V2 Visual Console (`127.0.0.1:8109`) |
| `xinghui plugins` | Inspect discovered plugins, priorities, and slash commands |
| `xinghui memory [show\|note\|forget\|correct\|search\|snapshots\|rollback]` | Manage Layer-1 Memory V2 summary, tombstones, and snapshots |
| `xinghui archive [describe\|search\|window]` | Inspect and full-text search Layer-2 SQLite FTS5 archives |
| `xinghui audit` | Run regression checks, 25-module AST static gate, and privacy audit |
| `xinghui map` | Regenerate compact AST signature map (`docs/REPO_MAP.md`) |

## Engineering Guarantees & Extensions

- **Acyclic 25-Module Core DAG**: `python scripts/static_gate.py` enforces zero circular imports, zero bare `except:` blocks, and event-loop safety across all 25 core Python modules in CI.
- **Opt-In by Default**: Every `enable_*` flag in `config.example.json` (`enable_plugins`, `enable_memory`, `enable_archive`) defaults to `false`.
- **Plugin System**: See [Plugin Development Guide](docs/plugins.md).
- **MCP Integration**: See [MCP Bridge Guide](docs/mcp.md).
- **QQ OneBot Setup**: See [Platform Setup Guide](docs/platforms.md).
- **Security & Privacy**: See [SECURITY.md](SECURITY.md) and [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under [MIT](LICENSE).
