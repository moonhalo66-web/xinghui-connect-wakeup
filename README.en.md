# XingHui · Portable AI Gateway & Wakeup Framework

[简体中文](README.md) | **English**

[![CI](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/ci.yml/badge.svg)](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/ci.yml)
[![Release](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/release.yml/badge.svg)](https://github.com/moonhalo66-web/xinghui-connect-wakeup/actions/workflows/release.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A portable, privacy-first AI messaging gateway and multi-channel wakeup framework featuring **One-Click Docker Deployment**, **Modular `gateway/` Architecture**, **Plugin API v1.0**, **MCP (Model Context Protocol) Auto Function Calling**, **Zero-Config Web & Memory V2 Visual Console**, and **Automated CI/CD Release Pipelines**.

## Architecture Overview

```mermaid
flowchart LR
    OB["OneBot v11 / NapCat / External Channels"] -->|HTTP Webhook| HTTP["gateway/http_app.py\n(GET /health, POST /)"]
    HTTP --> PROTO["gateway/protocol.py\n(HMAC Signature + Allowlist Guard)"]
    PROTO --> PLUG["gateway/plugins_hook.py\n(Plugin API v1.0 · Isolated Hooks & Commands)"]
    PLUG -->|0-Token Reply| SEND["OneBot / ChannelPlugin Outbound"]
    PLUG -->|Pass / Rewrite| QUEUE["gateway_queue / Aggregation"]
    QUEUE --> BRAIN["Model Backends\n(DeepSeek / Qwen / Claude / OpenAI / Ollama / MCP Tool Loop)"]
    BRAIN <--> MEM["Memory V2 Hybrid Recall\n(Summary + Tombstones + Deep Search)"]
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

# 3) Zero-Config Web Setup & Memory V2 Visual Console (http://127.0.0.1:8109)
docker compose --profile console up -d
```

## Unified CLI

Run directly via `python xinghui_cli.py <command>` or install locally (`pip install -e .`) to use `xinghui`:

| Command | Description |
|---|---|
| `xinghui version` | Show package, Python, and Plugin API versions |
| `xinghui configure` | Interactive account & model setup wizard |
| `xinghui check` / `xinghui doctor` | Offline config validation and live connectivity diagnostics |
| `xinghui run` | Start the QQ OneBot v11 gateway |
| `xinghui console` | Launch the Zero-Config Web & Memory V2 Visual Console (`127.0.0.1:8109`) |
| `xinghui plugins` | Inspect discovered plugins, priorities, and slash commands |
| `xinghui memory [show\|note\|search]` | Manage Memory V2 summary and anti-resurrection tombstones |
| `xinghui audit` | Run regression suite and privacy/secret audit gate |

## Memory V2 Reproducible Benchmark (24 Tasks)

Reproduce locally anytime with `python scripts/benchmark_memory_v2.py` (14-day / 612-message synthetic multi-session history, ~97.8 KB raw text, 4 objective dimensions × 6 tasks):

| Strategy | Implicit Prefs | Project Facts | Anti-Resurrection | Long-Tail Cold | Total (24) | Compression vs Full | P50 Latency |
|---|---:|---:|---:|---:|---:|---:|---:|
| **A. No-Memory (Last-10 Window)** | 0/6 (0.0%) | 0/6 (0.0%) | 3/6 (50.0%) | 0/6 (0.0%) | **3/24 (12.5%)** | 99.5% | 0.00 ms |
| **B. Strong Bilingual 2-gram RAG** | 3/6 (50.0%) | 6/6 (100.0%) | 0/6 (0.0%) | 6/6 (100.0%) | **15/24 (62.5%)** | 99.8% | 3.81 ms |
| **C. Memory V2 (Summary + Rollouts)** | 6/6 (100.0%) | 6/6 (100.0%) | 6/6 (100.0%) | 6/6 (100.0%) | **24/24 (100.0%)** | 98.0% | 6.04 ms |
| **D. Memory V2 Hybrid Recall** | 6/6 (100.0%) | 6/6 (100.0%) | 6/6 (100.0%) | 6/6 (100.0%) | **24/24 (100.0%)** | 97.7% | 10.92 ms |

> Note: This offline benchmark evaluates deterministic context-layer recall, anti-resurrection strictness, and compression ratio on synthetic data (not subjective LLM grading).

## Extensions & Security

- **Plugin System**: See [Plugin Development Guide](docs/plugins.md) (`plugin_api.py`, `plugin_manager.py`, fault-isolated command/message/channel hooks).
- **MCP Integration**: See [MCP Bridge Guide](docs/mcp.md) (`mcp_bridge.py`, HTTP & stdio JSON-RPC 2.0, `/mcp`, owner-only `/tool`, and opt-in `XINGHUI_ENABLE_MCP_TOOLS=1` automatic function calling).
- **Security & Privacy**: See [SECURITY.md](SECURITY.md) and [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under [MIT](LICENSE).
