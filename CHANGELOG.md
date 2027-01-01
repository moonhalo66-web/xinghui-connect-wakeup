# Changelog

All notable changes to `xinghui-connect-wakeup` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.2.0] - 2027-01-02

### Added
- **Zero-Config Web & Memory V2 Visual Console (`web_console.py`, `console_web/index.html`)**: Browser-based setup wizard with write-only secret handling (`.env`), live Memory V2 summary byte budget bar, search, ad-hoc note, correction, and anti-resurrection tombstone management, plus optional `XINGHUI_CONSOLE_TOKEN` auth and `xinghui console` / Docker `--profile console` support.
- **MCP (Model Context Protocol) Tool Bridge (`mcp_bridge.py`, `plugins/builtin_mcp.py`)**: Standard MCP JSON-RPC 2.0 client (HTTP & stdio), tool discovery (`/mcp`), owner-only `/tool` execution, OpenAI tool schema export, `mcp_servers.example.json`, and `docs/mcp.md`.
- **Test Coverage**: Added `tests/test_console_and_mcp.py` covering Web Console APIs, secret write-only guarantees, Memory V2 visual mutations, optional token auth, and MCP JSON-RPC discovery/execution/guards.

## [1.1.0] - 2027-01-02

### Added
- **Modular Gateway Package (`gateway/`)**: Extracted OneBot v11 signature/authorization (`gateway/protocol.py`), HTTP app & health builder (`gateway/http_app.py`), and plugin dispatch bridge (`gateway/plugins_hook.py`) out of `xinghui_qq_bot.py` with full backwards compatibility.
- **Unified CLI (`xinghui_cli.py`)**: Added `xinghui` console entry point (`version`, `configure`, `check`, `doctor`, `run`, `plugins`, `memory`, `audit`) and unit tests (`tests/test_cli.py`).
- **Architecture Docs**: Added Mermaid data-flow diagram and unified CLI quick reference to `README.md`.

## [1.0.0] - 2027-01-02

### Added
- **Docker One-Click Stack**: Added `Dockerfile`, `docker-compose.yml` (with optional `napcat` and `house` profiles), `.dockerignore`, configurable `XINGHUI_BIND_HOST`, and `GET /health` endpoint for container healthchecks.
- **Plugin Architecture (Plugin API v1.0)**: Added `plugin_api.py`, `plugin_manager.py`, drop-in `plugins/` discovery, fault-isolated command/message/channel hooks, built-in `builtin_ping` (`/ping`, `/plugins`) plugin, `WebhookChannelExample` adapter, plugin documentation (`docs/plugins.md`), and unit tests (`tests/test_plugins.py`).
- **CI/CD & Release Cadence**: Added GitHub Actions workflows for cross-platform testing, regression checks, privacy audit gating, Docker smoke builds (`.github/workflows/ci.yml`), and automated semantic-version GitHub Releases + GHCR image publishing (`.github/workflows/release.yml`).
- **Project Metadata & Docs**: Added `pyproject.toml`, `CONTRIBUTING.md`, and updated `README.md` with Docker, plugin, and release guides.
- **Memory V2 & Log Sentinel**: Portable `memory_v2.py` summary/tombstone memory engine and `log_sentinel.py` 0-token log monitor.
