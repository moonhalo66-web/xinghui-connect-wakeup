# Security Policy

## Supported Versions

Security fixes and privacy audit updates are maintained on the latest `main` branch and semantic-version releases (`v1.x`).

## Security & Privacy Architecture

`xinghui-connect-wakeup` enforces defense-in-depth by default:
- **Zero-Secret Commits**: `.env`, `active_brain.json`, `persona.txt`, `mcp_servers.json`, and `data/` are excluded by `.gitignore` and `.dockerignore`, and every CI build and release archive is gated by `scripts/privacy_audit.py`.
- **Loopback-First Listeners**: Both the OneBot webhook gateway (`8080`) and the Web Console (`8109`) bind to `127.0.0.1` by default unless explicitly overridden for containerized deployment.
- **Write-Only Secrets in Web Console**: `/api/config` never returns plaintext API keys or tokens; it only reports boolean presence flags and updates `.env` on non-empty writes. Optional `XINGHUI_CONSOLE_TOKEN` protects all `/api/*` endpoints.
- **Owner-Only Privileged Actions**: Direct `/tool` MCP invocation and memory mutations are restricted to verified owner routes.
- **Untrusted Message Boundary**: Inbound chat messages are treated as untrusted data and never parsed as shell commands or recipient overrides.

## Reporting a Vulnerability

Please **do not** open a public GitHub Issue for sensitive security vulnerabilities or credential leaks. Instead, report privately via GitHub Security Advisories on this repository with reproduction steps and impact scope.
