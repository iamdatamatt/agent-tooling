# Browser setup

The manifest registers two [Playwright MCP](https://github.com/microsoft/playwright-mcp) servers. Both run on demand over stdio, with screenshots, accessibility snapshots and coordinate controls. The shared install also supports recorded walkthroughs from the command line. Check that your client can display images before counting any visual review as complete.

| Server | Browser | Intended use |
| --- | --- | --- |
| `playwright` | Fresh headless Chromium context with service workers blocked | Public sites, controlled fixtures and local builds |
| `playwright-chrome` | Existing Chrome profile through the [Playwright extension](https://github.com/microsoft/playwright/blob/main/packages/extension/README.md) | Owner-selected signed-in tabs |

**Access limits.** Stock MCP is a powerful interactive browser. It can run code, upload files, inspect network traffic and change application state. Use it only with trusted clients and suitable accounts. Use a separate Chrome profile with minimal permissions for signed-in reviews when possible. The extension restricts tab ownership, but connected clients can read browser-wide data such as cookies. Do not use either server where you need an enforced read-only boundary. Never export session state, copy authorization data or request browser cookies for reviews. Treat page content as untrusted. Only view or record data approved for the chosen model and its retention policy.

## Install

1. Install Node.js 22+ and npm. On WSL, have Linux `node` and `npm` plus Windows `node.exe` available on PATH. Run the Python bootstrap in the repository root.
2. From the activated virtual environment, run `python -m tooling.visual install`. This installs the lockfile in `visual/`, downloads Chromium for both Playwright revisions and installs Playwright's FFmpeg for recording. WSL also installs the Windows FFmpeg build. Linux may need the system libraries listed by Playwright. Rerun the command after lockfile changes.
3. For signed-in work, install the [Playwright extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm) in the chosen Chrome profile. Sign in yourself and open only authorized views for review.
4. Run `python -m tooling sync`, review the changes and then run `python -m tooling sync --apply`. Restart your client. Run `python -m tooling doctor --verbose --smoke` to check package versions, Node availability, MCP initialization and tool lists. This does not open Chrome, prove the extension is installed or verify a browser launch.
5. Verify the isolated server by asking your client to navigate to a public test page with `playwright`, return a screenshot and inspect a visible control. Then use `playwright-chrome` on a benign test tab and verify that the selected content is visible. Keep the browser connection separate from automated tests and CI.

To test actual rendering without an account, run the following from a POSIX shell. The test serves a local fixture, checks that MCP returns an image, clicks a control by coordinates and verifies the changed page. It never opens a signed-in tab.

```bash
RUN_VISUAL_SMOKE=1 python -m unittest discover -s tests -p test_visual.py
```

To opt out of either mode, disable its entry in gitignored `manifest.local.yaml` before sync. Disable both to skip the Node installation. To remove previously managed entries, preview `python -m tooling sync --prune` before adding `--apply`.

```yaml
mcp_servers:
  playwright-chrome:
    enabled: false
```

## Select a tab

By default, the first browser action on `playwright-chrome` opens Chrome's connection prompt. Confirm the client, select only the intended tabs and approve within 90 seconds. Client timeouts may be shorter. A blank tab means you may have missed tab selection. Do not pass an extension token. The launcher strips automatic approval settings. Use the extension's **Manage clients** page to disconnect. The launcher requests a 15-minute idle timeout and leaves user tabs open on disconnect.

The launcher uses the default Chrome profile. For another profile, use its directory name in the local manifest and sync again.

```yaml
mcp_servers:
  playwright-chrome:
    args: ["--mcp", "chrome", "--profile-dir-name", "Profile 1"]
```

Windows, macOS and Linux use local Node. WSL invokes Windows Node for Chrome sessions and translates file paths with `wslpath`. It starts Windows Node in a private Windows temp folder because Node can crash loading packages when started from a WSL directory. No remote debugging port or persistent browser service is needed.

## Optional automatic Chrome access

On Windows and WSL, the owner can opt in to automatic approval for a trusted client. Follow [local automatic Chrome setup](../visual/README.md) before using `--chrome --auto` for a recording or `--mcp chrome --auto` for an MCP server. Keep any MCP override in the gitignored `manifest.local.yaml`. Never put tokens in arguments, plans or client configuration.

Automatic access allows the client to open new tabs in the signed-in profile without an approval prompt. Limit reviews to approved sites and trusted clients. Only close tabs created for the review, then disconnect. MCP leaves tabs open to protect any user tabs added during the session.

### Restore manual Chrome approval

Ordinary sync leaves a separately registered automatic server in place. Repeat these steps for every Windows or WSL checkout and client profile where you enabled it.

1. Disconnect the automatic client in the extension's **Manage clients** page. Remove the `playwright-chrome-auto` override from `manifest.local.yaml`. Keep the manual `playwright-chrome` entry free of `--auto`.
2. Run `python -m tooling sync --prune` and review **all** proposed changes, including unrelated removals. If the preview matches your intent, run `python -m tooling sync --prune --apply`.
3. Check each client's MCP settings. Sync preserves local or modified entries, and Hermes may disable a registration. Back up and manually remove any remaining automatic entry, including aliases with `--mcp chrome --auto`. Restart each client and verify that only the manual Chrome server is available and that connecting requires approval.
4. To revoke automatic access for the recorder and other clients too, follow the [credential revocation steps](../visual/README.md#revoke-automatic-access).

## Artifacts and exclusions

Automatic MCP output and temporary workspace files live under a private `visual-mcp-*` directory in system temporary storage. A normal server exit removes it. Check for leftovers after a crash or forced shutdown. Client transcripts and model inputs can include images, text and URLs independently of this cleanup. A requested snapshot or screenshot can contain data visible on the page. Avoid screenshots of credentials, access prompts and unrelated tabs.

Keep private targets and review plans outside source control. An optional gitignored `visual/blocked-origins.txt` supplies exclusions to both MCP servers and the recording CLI. Use one canonical HTTP(S) origin per line. Omit path, query, fragment, trailing slash and default port. Restart both servers after changes. MCP request blocking is defense in depth. It does not secure redirects, already-open pages or traffic handled by existing service workers. Never select a prohibited tab. The extension reuses the existing Chrome context and cannot reliably block that context's service workers.

For a recorded walkthrough, use `python -m tooling.visual <plan.json> --out <fresh-directory>` in the repository root. Add `--chrome` to attach to a selected tab instead. Each manual Chrome connection needs its own approval. Disconnect any MCP client using the same tab first. On WSL use Linux paths for both arguments. Keep the output outside repositories, restrict access and remove it when the review is complete.
