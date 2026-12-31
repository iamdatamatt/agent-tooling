# Verify a workstation

Run from the tooling checkout with its virtual environment active. Check
each native installation separately. A desktop app, its bundled CLI and a
standalone CLI can have different versions.

## What passes

| Check | What it establishes |
| --- | --- |
| `python -m tooling sync` | The preview shows no pending writes or conflicts. |
| `python -m tooling doctor` | Managed config and local prerequisites match. Review extra registrations even on a successful exit. |
| `python -m tooling doctor --verbose --smoke` | Local stdio servers initialize and list tools. CLI auth probes run. |
| `python -m tooling doctor --live-skills` | Selected clients discover shared skills. Run on a native installation with managed skills and a `parity_file` listing clients. |
| `python -m tooling doctor --live-mcps codex` | A fresh Codex app server discovers tools for the managed registrations. |
| `python -m tooling doctor --live-mcps claude` | Claude Code's MCP health check reports the managed registrations connected. |
| `python -m tooling desktop doctor --full-access` | Existing local permission fields match the optional full-access profile. Only check this target when intended. |

Run the two live MCP checks only for clients in use. They can start configured
servers and contact providers. No model turn is sent. Run them on the native
machine with the normal home. The Codex check uses a fresh process and its
first inventory page. A partial page fails verification. Claude's text output
can vary by version, language and workspace trust. Unknown states remain
unverified. Do not change trust just to make a check pass.

[SIP.ONE.FIVE](https://siponefive.com/mcp) provides public coffee ratings
and reviews without a login. After sync, run `hermes mcp test siponefive`
to check the connection. In a fresh session, ask for the top three cold
brews in Franklin with review links.

X Docs uses the shared `x-docs` HTTP registration. Codex's `node_repl`
is listed under `codex_app_managed_mcps`. Doctor identifies active entries
by name and excludes them from sharing suggestions in Codex only. This is
an inventory label, not a trust check. Live inventory can still show them
as additional registrations. Leave installation, executable paths and
environment to the app. Their absence does not count as drift.

Restart affected clients after config changes. Compare the live session's
MCP panel with discovery. A session may add native apps, plugins, terminal
tools and environment servers. A disabled legacy registration can coexist
with an active replacement. Compare names, source and actual capabilities.
A tool count alone cannot tell you whether the setup is correct.

## Local registrations

A non-quiet doctor run lists active extras for review. They do not fail the
check. Disabled entries appear in verbose output. There is no allowlist.
Prune leaves unowned registrations in place. Sync can still change the
connection for a matching name or rename a plain alias. Check UPDATE and
RENAME actions as well as PRUNE before applying.

Sync stops for review when a changed endpoint or command would inherit
authentication helpers, OAuth configuration or unrecognized client settings.
Confirm the destination and configure its credentials separately. Review
disabled registrations before reusing a server name or alias. Doctor flags a
missing configuration that previously held sync-owned entries.

Pruning needs an explicit `mcp_servers` mapping in the shared manifest.
To retire a single server, set `enabled: false` and review the preview.
Concurrent applies serialize access to the shared state. If an instruction
file changed after planning, review that edit and preview sync again.

Start by cleaning up known overlaps. Check for unique read functions, broader
write access, project references, credential helpers and native dependencies.
Archive the selected entries before removing them. Check live discovery
again. Then consider sharing a remaining tool if a recurring task needs it
on more than one host and existing tools cannot cover it. Keep personal
endpoints in private settings. An app dependency can stay local.

HTTP servers normally accept matching endpoint aliases. Set
`canonical_name: true` for a stable name, for example when scripts depend on
it. Preview sync before applying. Codex and Claude Code can rename one plain
HTTP alias without auth settings. Review external references first. Ambiguous,
customized or authenticated aliases require manual review. Other clients
require manual migration. The default Maps entry uses this option.

## Authentication

A saved OAuth record can outlive a working grant. If a remote server fails,
use the intended CLI's login for that server and repeat live discovery. A
provider CLI, a local MCP and a desktop connector can each have their own
credentials. Where authorized, follow discovery with a small read that
exercises the service. Keep results and account data out of logs.

For Google, compare the client ID and intended account on each machine.
The OAuth registration must support AI agents. Tool listing can succeed
before sign-in. Check a read per account and service, using an empty search
or a metadata request. A successful Analytics check says little about Gmail.
Check granted scopes, the AI-agent setting and administrator restrictions
before retrying consent. See [Google's setup guide](https://developers.google.com/workspace/guides/configure-mcp-servers).

Use `python -m tooling auth bing` in an interactive terminal. It validates
an existing key or prompts without echo and verifies the site list before
filling an empty field in the ignored bootstrap file. Do not regenerate a
working key to configure another machine.

## Desktop settings and hooks

[Desktop checks](desktop.md) separate local files and account settings.
Windows UI Automation requires Windows or WSL. On macOS, inspect accessible
panels or compare cropped screenshots supplied by the owner. A blocked
window is unverified. Never infer account sync from matching CLI files.
Check the shared instruction fields, Git settings, theme, connectors and
desktop access controls individually.

Verify the Claude Code SessionStart action and the tooling checkout's
post-merge and post-checkout hooks. By default these only warn and Codex
gets a written reminder. When [preflight](../README.md#quiet-startup-updates)
is enabled, review the new Codex command in `/hooks`. Verify both startup
commands and run `python -m tooling preflight --wait --quiet` twice.
The second run should print nothing when current. Check the sync preview
and run doctor independently to see all pending reviews.
