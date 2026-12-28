# Onboarding & Maintenance

## Add a new MCP server

For Slack, use the [shared read-only connection](slack.md) and authorize it once per OS environment.

1. For a shared server, add it under `mcp_servers:` in `manifest.yaml`. For a personal/machine-only server, add it to `manifest.local.yaml` (gitignored). Sync rejects settings it does not support, such as `env` and `headers`. Add those to the client's own entry after syncing, which keeps them, or read secrets from `.env`.
2. Preview and apply:
   ```bash
   python -m tooling sync
   python -m tooling sync --apply
   ```
3. Verify with `python -m tooling doctor --verbose --smoke`.

## Remove a server

1. Remove or set `enabled: false` in `manifest.yaml` (or `manifest.local.yaml`).
2. Preview with `python -m tooling sync --prune`, then repeat with `--apply`.
   Sync tracks ownership separately for each profile in `.sync-state.json`. It keeps manually added and locally edited entries. Older name-only records also stay in place. Inspect the preview before applying.

## Multi-machine workflow (e.g. MacBook Air)

When switching machines:
1. `git pull` in your local `agent-tooling` clone (the `post-merge` hook runs `doctor --quiet` automatically).
2. For browser dependency drift, run `python -m tooling.visual install` from the activated virtual environment. Review [browser setup](browsers.md) and preview `python -m tooling sync` before applying config changes with `--apply`.
3. Remote OAuth MCPs (`http` transport with `auth: oauth` — `openseo`, `sonos`, `craft`) require a one-time browser login per machine/harness (`doctor` checks config presence, not per-harness OAuth tokens).
4. Review skill and plugin actions in the sync preview too. Local [parity settings](../README.md#check-skill-discovery-and-plugin-overlap) can disable retired Codex plugins and overlapping plugin skills.

## Windows App Control note

Windows Smart App Control blocks unsigned native launchers (`uvx`, `pipx`) and some native extension DLLs (such as `grpc`'s `cygrpc`). Local servers in `servers/` intentionally use pure-Python + REST (`requests`, `google-auth`, `mcp>=2`) inside the repo `.venv`.
