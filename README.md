# agent-tooling

One canonical `manifest.yaml` for shared MCP servers and CLI instructions, synced across **Claude Code**, **Codex**, **Antigravity (`agy`)**, and **Hermes** on Windows, WSL, and macOS.

## Why this exists

- **Windows App Control friendly:** Runs local Python stdio MCP servers directly from a repo-local `.venv` over plain REST (`requests` + `google-auth`), avoiding unsigned `uvx`/`pipx` launchers and native `grpc` DLLs.
- **Per-machine clones, zero synced secrets:** Each machine (Windows, WSL, MacBook) keeps its own clone, `.venv`, `.env`, and OAuth tokens.
- **Loud drift detection:** `doctor --quiet` catches behind-origin clones, missing `.venv`, drifted harness configs, or missing auth before you start work.

## Layout

- `manifest.yaml` — Canonical shared MCP servers (`playwright`, `playwright-chrome`, `slack_workspace`, `google_data`, `google_workspace`, `bing_webmaster`, `openseo`, `maps_code_assist`, `sonos`, `craft`, `siponefive`, `x-docs`) and CLI presence/auth conventions (`cf`, `gh`, `gcloud`, `rg`). Harness-specific skills and plugins are intentionally excluded.
- `manifest.local.yaml.example` — Template for personal/machine-only MCP servers and local `skill_sources` (copy to `manifest.local.yaml`, gitignored).
- `visual/` — Pinned Playwright dependencies for isolated Chromium, selected Chrome tabs and recorded walkthroughs. See [browser setup and access](docs/browsers.md).
- `servers/` — Google Analytics, Search Console and Bing are read-only. The Workspace proxy can also send mail and change files or calendars with the appropriate OAuth grants. Writes require an explicit account.
- `tooling/` — `bootstrap`, `sync`, `doctor`, `auth`, and `hooks` commands.
- `docs/` — New-machine setup and onboarding guides.

For skill sources at `plugins/<name>/skills`, doctor checks incoming commits
and uncommitted changes across the whole plugin, including scripts and
templates. If the configured upstream on origin is gone, doctor compares
the plugin against `origin/main`. Use `doctor --verbose` to see the fallback
and full repository status. Fetch failures still trigger a warning.
Agent tooling and other skill source layouts keep repository-wide checks.

For Slack, follow the [one-time app setup and sign-in guide](docs/slack.md).
The read-only server shares one local user grant across clients in each OS environment.

## Quick start (new machine: macOS, Linux, WSL, or Windows)

Requires Python 3.11+ (uses `tomllib` and `mcp>=2`). The browser servers also need Node.js 22+ and npm. For WSL, install Node in Linux and Windows. See [browser setup](docs/browsers.md) to opt out or connect an existing Chrome tab.

```bash
git clone <repo-url> ~/code/agent-tooling
cd ~/code/agent-tooling

# 1. Create .venv, install deps, and seed .env from .env.example
./bootstrap.sh        # macOS / Linux / WSL  (use .\bootstrap.ps1 on Windows)

# Install the browser tools and matching Chromium builds
.venv/bin/python -m tooling.visual install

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

- `python -m tooling.visual install` — Install locked Node packages, browser builds and recording support. Rerun when the visual lockfile changes. Review [browser permissions](docs/browsers.md) before enabling access to a logged-in profile.
- `python -m tooling bootstrap [--upgrade]` — Create `.venv`, install `requirements.txt`, create `.env` if missing.
- `python -m tooling sync [--apply] [--prune] [--skip-instructions]` — Sync `manifest.yaml` (+ `manifest.local.yaml`) to installed harnesses. Dry-run by default; creates timestamped `.bak-*` backups before writing and keeps the newest five per file. `--prune` removes only unchanged servers created by sync in that profile. Legacy name-only records cannot establish ownership. Review those entries manually.
- `python -m tooling doctor [--quiet] [--verbose] [--smoke]` — Check git status/behind-origin (5-min cached fetch), `.venv`, harness config drift, MCP auth presence, required CLI presence (`--verbose`/`--smoke` also run CLI auth probes), and optional stdio `initialize` + `tools/list`. Note: remote OAuth MCPs (`openseo`, `sonos`, `craft`) require a one-time interactive login per harness (`doctor` reports presence, not per-harness OAuth state).
- `python -m tooling hooks {install|uninstall} [--apply]` — Wire `doctor --quiet` into Claude Code `SessionStart` and git `post-merge`/`post-checkout`. Existing custom Git hooks are preserved. Harnesses without hook support get a reminder block in `AGENTS.md` / `GEMINI.md`.
- `python -m tooling auth google [--account <name>] [--preset ga4_gsc|workspace|all] --client-secrets <file>` — The default `ga4_gsc` grants read-only access to Analytics and Search Console. Choose `workspace` for Workspace access including writes, or `all` for both sets. Signing in again replaces the saved credentials for that account. The names `auto` and `all` are reserved for routing.

If one login needs both services, choose `--preset all` only after reviewing
the combined access. Otherwise, use distinct `--account` names for
`--preset ga4_gsc` and `--preset workspace`.

For a shared OAuth registration, set `google_client_id` in the ignored
`manifest.local.yaml` to the expected client ID. Google sign-in checks the
client JSON before opening a browser. Doctor checks the saved account files
for the same ID. This catches a different registration, but does not verify
provider access. Check the AI agent setting in Google Auth Platform and test
a read after sign-in. Keep client secrets and user tokens out of Git.

### Verify the whole setup

Use [the workstation checklist](docs/verification.md) after sync. Run
`python -m tooling doctor --live-mcps codex` or replace `codex` with `claude`
to check the actual client. Ordinary doctor reports extra local servers for
review. A successful configuration check can still leave a provider signed out.

Run `python -m tooling auth bing` in a terminal to enter a key privately
or verify the current key against Bing.

## Quiet startup updates

Opt in on each machine using the `preflight` example in
`manifest.local.yaml.example`. Without local opt-in, preflight delegates to
doctor. Only list checkouts whose main branch you trust to run code on this
machine. Use the exact credential-free origin and an absolute path or `.`
for this checkout. Leave development checkouts off the list.

After reviewing each preview, run the following from the activated environment.

```sh
python -m tooling hooks install
python -m tooling hooks install --apply
python -m tooling sync
python -m tooling sync --apply
python -m tooling preflight --preview
python -m tooling preflight --wait --quiet
```

Review the command in Codex `/hooks` once per installation. Untrusted hooks
are skipped. Codex and Claude Code use SessionStart at startup, resume and
fork. Other managed clients use a written reminder. Git hooks stay diagnostic.
Run hooks install and sync again after disabling preflight to restore the
warning-only setup.

- `preflight --quiet` checks local credentials and settings, repairs missing
  links and refreshes unchanged instruction blocks recorded by an explicit
  sync. Edited blocks, foreign links, dependencies, access changes and MCP
  registrations need review. Existing backups and file locks still apply.
- A background process checks for incoming changes at most every five minutes
  under normal conditions. It only fast-forwards clean main checkouts tracking
  the expected origin/main. It installs approved pins from the local registry
  after verifying hashes and previous receipts. It never advances pins.
  Failures appear at the next start and retries back off to an hour.
- The default weekly check reports candidates once per report. Choose
  `report: scheduled` for an existing weekly writer with a nine-day fallback.
  On a second host use `report: shared` and link its registry
  `.check-report.yaml` to the writer's file of the same name. Keep any legacy
  `report.yaml` receipt. Only one host should update a shared settings checkout.
- Successful runs stay quiet. Inspect `.preflight/updates.log` locally or
  set `notify: true` for an update message. `--preview` uses existing Git refs
  and makes no changes. Use `--wait` before launching a client when the first
  prompt needs current files. Background changes may require a fresh session.
  The local check cannot prove a saved OAuth grant still works.

## Updating an installation

Run the bootstrap script after pulling updates to install required packages. Preview sync before applying it. Reinstall managed hooks with `python -m tooling hooks install --apply` from the activated environment. Custom Git hooks are skipped.

An explicit `--home` selects the target profile even when harness-specific configuration directories are exported. The option works before or after the subcommand. Google login files use `GOOGLE_TOKEN_DIR` from the process environment, then the repository's local `.env`, then the default per-user directory. Relative token directories resolve from the repository root. Keep login files outside shared directories.

A leading `~` in the token directory uses the selected home. Workspace
resolves that directory once per request and skips invalid discovered account
folders with a warning. Explicit account lists must be valid. Endpoint,
method and permission errors leave a failed lookup inconclusive.

Use numeric GA4 property IDs and JSON objects for dimension filters. Realtime
reports default to `activeUsers` and historical reports to `sessions`.
Search Console uses Pacific dates, including the end date when only a start
date is supplied. Rolling Search Console ranges end two days ago.

Rolling reports count both endpoints. A 28-day request covers 28 dates. For more results, pass `nextPageToken` as `page_token` to `ga4_list_properties` (or `--page-token` to the properties CLI), and `nextCursor` as `cursor` to `workspace_list_tools`. Workspace fallback reads return `status: "incomplete"` and `found: null` when an account fails and none succeeds, unless all report absence. For fan-out reads, check each entry in `results` for `ok` and its result or error. Named-account calls return the service result directly in `result` or raise a request error.

### Private writing preferences

Optionally set `preferences_file` in **gitignored** `manifest.local.yaml` to an absolute
path outside the checkout. Windows and WSL can reference the same file using their
respective native paths. Keep this YAML file local and free of credentials.

```yaml
shared: "Lead with the answer."
branch_prefix: "team/"
pull_request: |
  Lead PRs with what changed, why and how it was verified. Keep risks and
  reviewer actions visible. Collapse long logs and agent notes in a
  <details> block with a descriptive <summary>.
skydive: "Keep spoken updates short."
claude-desktop: "Use brief headings."
agents: "Use repository conventions when reviewing code."
cli: "Explain non-obvious commands."
```

Only `shared` is required. Optional `branch_prefix` and `pull_request` apply to
all rendered guidance. Use slash-terminated prefix segments with letters,
digits, underscores and internal hyphens. These instructions guide new work.
They do not rename branches or change existing pull requests.

Use `python -m tooling instructions show shared` for the ChatGPT and Codex
account fields. In ChatGPT Settings > Git, enter the same prefix and PR
instructions in their dedicated fields. Check with `desktop doctor --live`.
Claude Desktop's Code panel may show the prefix without the final slash.
Use `desktop backup --live` to compare it while Settings is open.

Preview with `python -m tooling sync`. Applying it updates
managed sections of global Codex, Claude Code and Antigravity guidance (shared + agents + cli)
and existing Hermes SOUL.md files including local profiles (shared + agents). Existing
Hermes profile tools are unchanged unless explicitly selected for sync. Reapply on each host after editing the file.
Each distinct applied version is backed up as plain YAML in
`~/.config/agent-tooling/backups/`. Restore by copying a snapshot to the private
file and previewing sync again. Keep these backups and harness files private.
Use `--skip-instructions` to leave guidance files alone. Sync still processes
skill links, Hermes skill directories and configured plugin rules. Review
the preview before applying it. Doctor reports instruction drift.

For desktop fields, run `python -m tooling instructions show skydive` or
`python -m tooling instructions copy skydive` and paste into Skydive custom
instructions. Substitute `claude-desktop` for Claude personal instructions.
Copy replaces the clipboard. The desktop commands only include shared text and
the selected override. They do not read app settings, change memory, or verify
that the text has been pasted.

### Optional clients

To manage just Codex and Claude Code, add `disabled_clients: [agy, hermes]`
to `manifest.local.yaml`. You can omit either name to keep managing that client.
The default still includes all four. Preview with `python -m tooling sync`.

This skips the selected clients during sync, access changes and drift checks.
Existing files stay in place. Desktop backups still inventory all installed
clients. Shared directories such as `~/.agents/skills` remain shared, so other
apps that scan them can still discover skills.

### Desktop and CLI settings

See [desktop inventory and access defaults](docs/desktop.md) for private YAML
snapshots, schema options, drift checks, and optional Windows UI inspection.
The regular sync command never changes approval or sandbox defaults.

### Optional shared GitHub skills

Point `skill_registry` in the ignored `manifest.local.yaml` at an absolute path to a private `skills.yaml`. For example, the registry can contain the following.

```yaml
design:
  github: vercel-labs/agent-skills
  include: [web-design-guidelines]
```

Use `include: ["*"]` to review every skill under a repository's `skills/` directory. Only use trusted sources. The tool fetches a Git archive without running skill scripts. Skills can still instruct agents to run code or fetch changing online content.

From the activated virtual environment, review new or updated sources individually.

```sh
python -m tooling skills diff design
python -m tooling skills update design --revision <reviewed-full-commit-sha> --apply
python -m tooling skills install --apply
python -m tooling skills status
python -m tooling sync
python -m tooling sync --apply
python -m tooling doctor
```

Back up both registry YAML files privately. The sibling `skills.lock.yaml` records commits and SHA-256 digests of relative filenames and bytes. On a new host or after pulling a lock change, start at install. GitHub must still serve the commit. Installation stages a complete source before replacing its local directory and refuses unmanaged or edited content. Back up and move aside conflicts before retrying. When retiring skills, manually retire the affected links and move the previous source directory aside. Keep working repositories under `skill_sources` as usual.

Sync links the verified copies under `~/.agents/skills` and `~/.claude/skills` and adds external directories to an existing Hermes installation. To include named Hermes profiles, add e.g. `hermes_skill_profiles: [research]` in the local manifest. Plugin cache overlap is informational and does not establish activation. Restart clients to reload skills.

Schedule `python -m tooling skills check --report` weekly from this checkout. It checks selected content against upstream HEAD and saves a local report at `~/.local/share/agent-tooling/registry/.check-report.yaml`. Exit codes are 0 for current, 1 for updates and 2 for errors. Doctor checks pending updates per source and flags reports older than nine days. It still reads old reports until the next weekly check. Checks never approve revisions or change installed skills.

### Check skill discovery and plugin overlap

A registry source can use `directory: plugins/example/skills` to select a nested skills directory in a trusted upstream repository. The lock pins the directory and revision. Only the selected skill files are installed. Review the publisher's license, tool requirements, command aliases and any plugin-specific dependencies separately.

In the ignored local manifest, use `parity_file` to point to a private YAML file such as the following.

```yaml
parity:
  clients: [codex, claude, agy]
  windows_clients: [hermes, hermes/research]
  windows_agy_manifest: true
  retired_claude: []
  retired_codex: []
  prefer_local: []
  retired_hermes_prefixes: []
```

- Run `python -m tooling doctor --live-skills --smoke --verbose` on each host to compare runtime command names to managed skills, then initialize and list tools on local stdio servers. The clients start without model prompts. Antigravity creates an empty ACP session. Cloud permissions, OAuth grants and project-specific context can still differ. Ordinary doctor runs check configuration, extra copies and disabled or duplicate MCPs without launching agent sessions.
- On Windows, `windows_agy_manifest` adds selected directories to Antigravity's global skills.json during sync. This works when junctions are skipped. Enable it only for sources whose include lists should be managed. Add `hermes_mcp_profiles: [research]` separately to the local manifest to extend the shared MCP set to an existing trusted profile. Keep profile credentials separate.
- Use exact plugin IDs (`name@marketplace`) in the retired lists after reviewing their other capabilities. Sync disables retired Codex registrations. Doctor reports enabled retired Claude plugins so you can use the vendor CLI to disable them. For Codex plugins in `prefer_local`, sync adds file-specific disable rules for overlaps with locked skills. The plugin connection stays installed. Review previously disabled paths when retiring a registry source. Use retired Hermes prefixes to detect legacy copies like `vendor-example` alongside `example`.
- For a desktop check, open ChatGPT Settings > Plugins > Skills and Antigravity Plugins > Installed > Skills & Rules. Skip the Antigravity panel if `agy` is disabled. Run `python -m tooling desktop doctor --live-skills` against the enabled English UI panels. This compares labels and the ChatGPT enabled count. Use `desktop backup --live` separately with the three Settings windows open for allowlisted preferences and Claude guidance. These controls can change with app versions. Regular cloud chats have separate skill stores.

## Pull request checks

Linux, Windows, visual tests and secret scanning run on every PR. Native macOS
tests also run unless the only changes are to `README.md`, `SECURITY.md`,
`.github/PULL_REQUEST_TEMPLATE.md` or Markdown files directly under `docs/`.
An empty or unreadable diff still runs macOS. Renaming code into a documentation
path counts as a code change.

Once you're ready to merge, choose **Enable auto-merge** on the PR to let
GitHub merge it when all required checks pass.
