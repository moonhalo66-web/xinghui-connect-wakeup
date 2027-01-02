# Changelog

All notable changes to `xinghui-connect-wakeup` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.0.1] - 2027-01-02

### Fixed (Install & Security Hardening / 冷装修复与安全加固)
- **Clean-Room `install.py` Plugin Discovery (`plugin_manager.py`)**: Fall back to `xc.CODE / "plugins"` when `xc.ROOT / "plugins"` does not exist, fixing a bootstrap bug where fresh `python install.py` runs (which set `XINGHUI_BASE_DIR` to a temporary directory) failed to discover built-in plugins (`builtin_ping`, `builtin_mcp`).
- **Fail-Closed Non-Loopback Console Auth (`web_console.py`, `docker-compose.yml`)**: Refuse binding the Web Console to any non-loopback host (`0.0.0.0`, `::`, LAN IP) with exit code `2` unless `XINGHUI_CONSOLE_TOKEN` is set; enforce runtime fail-closed `401` with constant-time `hmac.compare_digest` verification and restrict `docker-compose.yml` console port publish to `127.0.0.1`.
- **Automated Release Notes Pipeline (`.github/workflows/release.yml`)**: Extract the matching version section from `CHANGELOG.md` (with GHCR pull command & `SHA256SUMS.txt` checksum block) into GitHub Releases automatically instead of publishing empty auto-generated changelog stubs.
- **Clean-Room Cloud Install & Live Container E2E (`.github/workflows/ci.yml`)**: Added a clean-room archive install + live cross-process HTTP OneBot v11 E2E job and live Docker container health/auth verification in CI.
- **Documentation Alignment (`README.md`, `README.en.md`)**: Tightened positioning wording and documented the non-loopback/Docker `XINGHUI_CONSOLE_TOKEN` requirement.

## [2.0.0] - 2027-01-02

### Changed (Architecture Convergence)
- **Focused Public Gateway Core**: Pruned 85 bundled personal-companion, media, and external-runtime files (embedded Node `self-memory`, `house_web`, desktop voice/TTS, Qzone/Douyin/Bilibili browser automations, weather/reminder/care daemons, and custom IDE/harness bridges) so the repository is a lean, auditable, standalone AI gateway.
- **Strict 25-Module Acyclic DAG**: Moved provider configuration validation (`PROVIDERS`, `provider_settings`) into `xh_config.py` and decoupled `memory_v2.py` from `shared_memory.py`. Expanded `scripts/static_gate.py` to check **all 25 core Python modules** with **0 circular dependencies** and **0 anti-patterns**.
- **Native Two-Layer Memory Architecture**:
  - **Layer 1 (`memory_v2.py`)**: Self-contained pinned summary (`<=8.5 KB`), bilingual 2-gram rollout search, conflict detection, anti-resurrection tombstones, secret redaction, snapshots/rollback, audit log, and physically isolated multi-vaults — directly powers owner `记住：...` commands and private system prompt injection with zero Node.js dependency.
  - **Layer 2 (`chat_archive.py`)**: Slimmed to ~325 lines of clean, opt-in SQLite WAL + FTS5 trigram conversation archiving with context-window expansion and live recall revocation (`[已撤回]`), exposed via `xinghui archive`.
- **Lean Runtime Footprint**: Slimmed `xinghui_qq_bot.py` (~150 lines) and reduced runtime dependencies from 9 packages to **4 core packages** (`aiohttp`, `requests`, `python-dotenv`, `filelock`).
- **Unified Web Console & CLI**: Removed the legacy `basic`/`full` mode split and duplicate dashboard service (`xinghui-house`); consolidated controls (`enable_plugins`, `enable_memory`, `enable_archive`) into `web_console.py` and `xinghui_cli.py` (`v2.0.0`).
- **Honest Documentation**: Removed the synthetic `24/24` self-authored benchmark table from READMEs and tightened all config templates (`config.example.json`, `.env.example`), Docker Compose, and CI workflows to match the v2.0 architecture.

### Upgrading from v1.x
- **Removed modules**: Users relying on embedded Node `self-memory`, `xinghui-house`, voice/TTS, or Qzone/Douyin/Bilibili automations should stay on `v1.3.0`.
- **Config migration**: Remove legacy `mode` (`basic` / `full`) keys from `active_brain.json` and explicitly set `"enable_plugins": true`, `"enable_memory": true`, or `"enable_archive": true` for any opt-in subsystem you use (all `enable_*` flags default to `false` in `v2.0`).
- **Docker Compose**: Replace `--profile house` / `xinghui-house` with `docker compose --profile console up -d` (after setting `XINGHUI_CONSOLE_TOKEN` in `.env`), then verify with `xinghui check && xinghui doctor`.

## [1.3.0] - 2027-01-02

### Added
- **Memory V2 Two-Tier Hybrid Recall (`memory_v2.hybrid_recall`)**: Bilingual 2-gram search with tombstone filtering across summary, rollouts, and cold archives.
- **MCP Automatic Function-Calling Loop**: Added `mcp_bridge.run_openai_tool_loop` and opt-in `XINGHUI_ENABLE_MCP_TOOLS=1` integration in `openai_brain_adapter.py`.
- **International Open-Source Polish**: Added English documentation (`README.en.md`), security policy (`SECURITY.md`), and GitHub Issue / PR templates.

## [1.2.0] - 2027-01-02

### Added
- **Zero-Config Web & Memory V2 Visual Console (`web_console.py`, `console_web/index.html`)**: Browser-based setup wizard with write-only `.env` secret handling, Memory V2 live budget bar, search, note/correction/tombstone management, and optional `XINGHUI_CONSOLE_TOKEN` auth.
- **MCP (Model Context Protocol) Tool Bridge (`mcp_bridge.py`, `plugins/builtin_mcp.py`)**: Standard MCP JSON-RPC 2.0 client (HTTP & stdio), `/mcp` discovery, owner-only `/tool` execution, and OpenAI tool schema export.

## [1.1.0] - 2027-01-02

### Added
- **Modular Gateway Package (`gateway/`)**: Extracted OneBot v11 protocol validation (`gateway/protocol.py`), HTTP app factory (`gateway/http_app.py`), and plugin dispatch hook (`gateway/plugins_hook.py`).
- **Unified CLI (`xinghui_cli.py`)**: Added `xinghui` console entry point (`version`, `configure`, `check`, `doctor`, `run`, `plugins`, `memory`, `audit`).

## [1.0.0] - 2027-01-02

### Added
- **Docker One-Click Stack**: Added `Dockerfile`, `docker-compose.yml`, `.dockerignore`, configurable `XINGHUI_BIND_HOST`, and `GET /health` endpoint.
- **Plugin Architecture (Plugin API v1.0)**: Added `plugin_api.py`, `plugin_manager.py`, drop-in `plugins/` discovery, fault-isolated hooks, `builtin_ping`, and `WebhookChannelExample`.
- **CI/CD & Release Cadence**: Added GitHub Actions workflows (`.github/workflows/ci.yml`, `.github/workflows/release.yml`) and `pyproject.toml`.
