# Desktop inventory and access defaults

Use the repository virtual environment. Examples assume it is active.
Run the file checks separately in each native Windows, WSL, macOS or Linux clone.

## Inspect and back up

```sh
python -m tooling doctor --quiet
python -m tooling desktop doctor --full-access
python -m tooling desktop backup
python -m tooling desktop backup --schemas
python -m tooling desktop backup --compare /path/to/previous.yaml
```

Each backup writes a new plain YAML file to `~/.config/agent-tooling/backups/`.
Keep that directory private. The inventory includes the private writing preferences,
MCP names, selected global settings, and a mapping of related desktop controls.
It omits MCP arguments, environment variables, raw account data, learned memories,
trust lists, session contents, and tokens. The inventory is a selective recovery aid.
Keep private backups off-device in encrypted storage if needed.

* `settings` contains explicitly configured fields. Null means unset, unavailable,
  or not a simple scalar. See `access_targets` for the optional comparison profile.
* `--schemas` fetches three public JSON schemas over HTTPS. No local settings are
  uploaded. The catalog records top-level key presence, types, defaults and choices
  where published. It also reads literal keys from an installed Hermes
  `hermes-agent/hermes_cli/config_defaults.py` without running that source.
  Versions can differ. An unlisted key is a review item, not an instruction to delete it.
* `--compare` uses a trusted previous backup from either host. Pairs of values are
  ordered previous then current. Desktop changes list field names. MCP comparison
  uses literal names, so two aliases can refer to the same endpoint.
* Restore the `preferences` mapping to the private preferences YAML and preview
  `python -m tooling sync`. Review other values individually. Do not import the
  whole inventory into a vendor settings file.

## Inspect Mac apps

File inventory also reads the names of local servers in Claude Desktop's
user config on macOS. Check Extensions and account connectors in the app.
Claude Code has a separate MCP configuration. ChatGPT local Codex settings
can share a file with the CLI. Account instructions, cloud settings and
native plugin state require separate verification. The Windows UI scripts
cannot inspect Mac windows. See [verification](verification.md).

## Inspect Windows apps

```sh
python -m tooling desktop doctor --live
python -m tooling desktop backup --live --schemas
```

These are opt-in, interactive Windows UI Automation checks. WSL can use Windows
PowerShell. If RemoteSigned blocks a WSL network path, point `windows_checkout`
in the WSL clone's ignored `manifest.local.yaml` at the Windows clone's mounted
directory. The two scripts must match after line-ending normalization. Keep the
Windows execution policy in place.

Use the English interface, finish active edits, and leave the windows alone
during inspection. These commands navigate settings. They do not save any edits.
They operate on the signed-in desktop even if you select another filesystem
profile. They never run from startup hooks.

* For `doctor --live`, open ChatGPT with Skydive configured. This compares ChatGPT,
  Codex Cloud and Skydive instruction fields with the private guidance. When
  configured, it also compares the Git panel's branch prefix and pull request
  instructions with `branch_prefix` and `pull_request`. A missing
  field, different text, or changed UI fails the check. Local agent files remain
  the responsibility of regular doctor.
* For `backup --live`, leave Settings open in ChatGPT, Claude and Antigravity at the
  same time. It reads allowlisted controls and compares Claude's account guidance.
  With a configured prefix, the Code panel also reports whether the prefix
  matches, allowing for a hidden trailing slash.
  The report marks absent windows, panels or unreadable values. A switch accepts
  true or false. The choices section lists known dropdown values. Installed
  versions and policies can change the available options. A backup can be partial.
* The [settings map](../tooling/desktop.yaml) defines English control labels and
  equivalent intentions. Avoid generic clicks and never record arbitrary text
  from the UI. Review app-specific prompts manually when changing shared guidance.

## Optional unrestricted local access

This lets agents run commands and modify files outside the workspace without
routine confirmation. A malicious instruction or mistake can affect the entire
user account. Use only for trusted workloads. No ordinary sync, backup, hook,
or settings scan enables this behavior.

```sh
python -m tooling desktop sync --full-access
python -m tooling desktop sync --full-access --apply
python -m tooling desktop doctor --full-access
```

Only existing user files are updated. Review the dry run first. The tool creates
adjacent private `.bak-*` files before replacement. Restore the corresponding
backup to roll back. Restart or begin a new session after changing defaults.
Set `check_full_access: true` in the ignored local manifest to flag CLI setting
differences in routine doctor checks. This never applies changes.

| Product | How the settings correspond |
|---|---|
| [Codex](https://learn.chatgpt.com/docs/sandboxing) | Local ChatGPT and CLI use the selected machine's config. Windows and WSL have separate homes. The integrated terminal shell is independent. |
| [Claude Code](https://code.claude.com/docs/en/desktop) | User permissions.defaultMode applies to local sessions. Enable Allow bypass permissions mode in the Code panel if available. Cloud sessions do not support bypass. Desktop and CLI can have additional connectors. |
| [Antigravity CLI](https://antigravity.google/schemas/v1/settings.json) | File access, sandbox, artifact review and tool permission are independent. The [desktop preset](https://antigravity.google/docs/agent-settings/) is separate. Set Turbo through the desktop UI if intended. |
| Hermes | Profile settings are checked only. Use the installed Hermes CLI to set approvals.mode to off in each intended profile. Unattended modes, hard stops and deny rules remain separate. |

Existing explicit restrictions, project overrides, cloud policy and native
confirmation requirements may still apply. The check compares saved settings,
not effective authorization for every operation. Keep secrets, project trust,
browser permissions, account access, git publishing, and model IDs local.
