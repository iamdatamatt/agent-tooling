# agent-tooling

One canonical `manifest.yaml` for shared MCP servers and CLI instructions, synced across **Claude Code**, **Codex**, **Antigravity (`agy`)**, and **Hermes** on Windows, WSL, and macOS.

## Why this exists

- **Windows App Control friendly:** Runs local Python stdio MCP servers directly from a repo-local `.venv` over plain REST (`requests` + `google-auth`), avoiding unsigned `uvx`/`pipx` launchers and native `grpc` DLLs.
- **Per-machine clones, zero synced secrets:** Each machine (Windows, WSL, MacBook) keeps its own clone, `.venv`, `.env`, and OAuth tokens.
- **Loud drift detection:** `doctor --quiet` catches behind-origin clones, missing `.venv`, drifted harness configs, or missing auth before you start work.

## Layout

- `manifest.yaml` — Canonical shared MCP servers (`google_data`, `bing_webmaster`, `openseo`, `maps_code_assist`, `sonos`, `craft`) and CLI presence/auth conventions (`cf`, `gh`, `gcloud`, `rg`). Harness-specific skills and plugins are intentionally excluded.
- `manifest.local.yaml.example` — Template for personal/machine-only MCP servers and local `skill_sources` (copy to `manifest.local.yaml`, gitignored).
- `servers/` — Read-only stdio MCP servers (`google_data_mcp.py`, `bing_webmaster_mcp.py`).
- `tooling/` — `bootstrap`, `sync`, `doctor`, `auth`, and `hooks` commands.
- `docs/` — New-machine setup and onboarding guides.

## Quick start (new machine: macOS, Linux, WSL, or Windows)

Requires Python 3.11+ (uses `tomllib` and `mcp>=2`).

```bash
git clone <repo-url> ~/code/agent-tooling
cd ~/code/agent-tooling

# 1. Create .venv, install deps, and seed .env from .env.example
./bootstrap.sh        # macOS / Linux / WSL  (use .\bootstrap.ps1 on Windows)

# 2. Add secrets to .env (gitignored) and authenticate Google OAuth if using google_data
#    BING_WEBMASTER_API_KEY=...
.venv/bin/python -m tooling auth google --account workspace --client-secrets path/to/client_secret.json

# 3. Preview changes (dry-run by default), then apply
.venv/bin/python -m tooling sync
.venv/bin/python -m tooling sync --apply

# 4. Install drift-check hooks (Claude Code SessionStart + git post-merge/post-checkout)
.venv/bin/python -m tooling hooks install --apply

# 5. Verify everything + smoke-test stdio MCPs
.venv/bin/python -m tooling doctor --verbose --smoke
```

On Windows, replace `.venv/bin/python` with `.venv/Scripts/python.exe`.

## Commands

- `python -m tooling bootstrap [--upgrade]` — Create `.venv`, install `requirements.txt`, create `.env` if missing.
- `python -m tooling sync [--apply] [--prune] [--skip-instructions]` — Sync `manifest.yaml` (+ `manifest.local.yaml`) to installed harnesses. Dry-run by default; creates timestamped `.bak-*` backups before writing. `--prune` removes only servers previously owned by `sync` (tracked in `.sync-state.json`).
- `python -m tooling doctor [--quiet] [--verbose] [--smoke]` — Check git status/behind-origin (5-min cached fetch), `.venv`, harness config drift, MCP auth presence, required CLI presence (`--verbose`/`--smoke` also run CLI auth probes), and optional stdio `initialize` + `tools/list`. Note: remote OAuth MCPs (`openseo`, `sonos`, `craft`) require a one-time interactive login per harness (`doctor` reports presence, not per-harness OAuth state).
- `python -m tooling hooks {install|uninstall} [--apply]` — Wire `doctor --quiet` into Claude Code `SessionStart` and git `post-merge`/`post-checkout`. Harnesses without hook support get a reminder block in `AGENTS.md` / `GEMINI.md`.
- `python -m tooling auth google [--account workspace] --client-secrets <file>` — Run local browser OAuth for read-only GA4 + Search Console scopes.
