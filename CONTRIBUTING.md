# Contributing to XingHui

Welcome! Contributions of bug fixes, channel/command plugins, documentation, and tests are appreciated.

## Local Development Workflow

1. Create a Python 3.11–3.13 virtual environment and install dependencies:
   ```bash
   python -m venv .venv
   pip install -r requirements.txt
   ```
2. Run all offline checks before opening a Pull Request:
   ```bash
   python scripts/static_gate.py
   python -m unittest discover -s tests -v
   python scripts/regression_check.py
   python scripts/privacy_audit.py
   ```
3. Never commit `.env`, `active_brain.json`, `persona.txt`, `data/`, logs, real account numbers, personal paths, or credentials.

## Plugin Contributions

- New plugins should inherit `BasePlugin` or `ChannelPlugin` from [`plugin_api.py`](plugin_api.py).
- Keep third-party dependencies minimal or optional.
- Include unit tests under `tests/` covering normal paths and error handling.
- See [`docs/plugins.md`](docs/plugins.md) for the full Plugin API v1.0 specification.

## Release Cadence

This repository follows Semantic Versioning (`vMAJOR.MINOR.PATCH`):
- Every push and PR to `main` runs the CI matrix (`ubuntu-latest` + `windows-latest`), regression checks, privacy audit gate, and Docker smoke build.
- Pushing a version tag (e.g. `git tag v2.0.0 && git push origin v2.0.0`) triggers `.github/workflows/release.yml`, which re-verifies all tests, audits the packaged ZIP archive via `privacy_audit.py --archive`, publishes a GitHub Release with SHA256 checksums, and pushes container images to GHCR.
