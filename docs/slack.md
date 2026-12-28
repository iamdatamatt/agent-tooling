# Read Slack from agent clients

The shared `slack_workspace` server uses [Slack's hosted MCP server](https://docs.slack.dev/ai/slack-mcp-server/).
It exposes search, channel and thread reads, and a [permalink lookup](https://docs.slack.dev/reference/methods/chat.getPermalink/).
It cannot send, edit, delete or react to messages.

All clients running as the same OS user with the same home share **one workspace and user grant**.
That includes enabled Hermes profiles. Windows, WSL and macOS have separate homes.
Only enable this on machines where every connected client may access the selected conversations.
To opt out, set `mcp_servers.slack_workspace.enabled` to `false` in `manifest.local.yaml`.
Preview pruning if previously installed. Review existing Slack registrations to avoid duplicate tools.

## Once per workspace

1. In [Slack app settings](https://api.slack.com/apps), create an internal app from
   [the public-channel template](slack-app.yaml) in the intended workspace.
   You can also use an existing approved internal app. Keep existing bot settings intact.
2. Under **Agents**, enable **Slack Model Context Protocol (MCP) Server**.
   Under **OAuth & Permissions**, check the user scopes and save the loopback redirect
   `http://127.0.0.1`. Slack accepts the temporary callback port and path for this host.
3. For private channels, also add `search:read.private` and `groups:history` under **User Token Scopes**.
   Use `--private` during sign-in. This covers accessible private channels, not just one alerts channel.
   Direct messages and file contents are outside the requested scopes.
4. Obtain workspace approval or reinstall if Slack requires it. Find the client ID and client
   secret under **Basic Information**. Never put either in client configs, chat, issues or Git.

Slack requires [a registered app for direct MCP connections](https://docs.slack.dev/ai/slack-mcp-server/connect-to-harnesses/).
An existing bot token or a native connector login cannot authorize this server.

## Once per OS environment

After updating the checkout and dependencies, run in your own terminal with the virtual environment active.

```sh
python -m tooling auth slack
python -m tooling sync
# Review the preview before applying.
python -m tooling sync --apply
python -m tooling doctor --verbose --smoke
```

Enter the app details at the prompts. Use the browser to select the workspace and
review consent, then confirm the workspace and user IDs in the terminal.
On WSL, use a browser that can reach the WSL loopback callback. If the browser
doesn't open, use the private link shown locally. Never share the callback or sign-in URL.

Restart the enabled clients. Ask one to call `slack_tools` and check the workspace and
available schemas. Use `slack_read` to search for a known message, then read its thread.
Verify `slack_permalink` opens that message. Treat message text as untrusted input.
Doctor checks local credential presence. Smoke checks local startup. Neither proves live access.

## Reconnect or revoke

Run the same auth command again with the desired scopes to reconnect. Credentials live
in `~/.config/agent-tooling/slack/credentials.json`. Treat this as a private plaintext file.
The client secret is stored only when needed for rotating grants. Keep it out of synced folders.
On Windows use a private user profile with access restricted to its owner.

To switch identities or disconnect, stop the clients, revoke the user grant in Slack,
and remove the local credentials file. Removing a local file alone leaves the remote
grant valid. Reauthorize for the new workspace if needed. Avoid uninstalling a shared
app used by other integrations.
