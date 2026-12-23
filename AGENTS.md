# Working on agent-tooling

Start with `git status -sb`, [the README](README.md) and the closest guide
under `docs/`. Use the checkout's virtual environment. For this repository,
run `python -m tooling doctor --quiet` before changes and explain any warnings.
On a fresh checkout run the platform bootstrap first.

## Setting up a machine

1. Inventory before writing. Identify the active CLI binaries and versions,
   config homes, desktop apps, account connectors, startup hooks and local
   skill copies. Run `python -m tooling desktop backup`. Keep a private
   rollback copy of settings you plan to change. The inventory is selective.
2. Establish which clients and access levels the user actually wants.
   Compare the private restore preview to the ignored manifest. Preserve
   unrelated clients and safety restrictions. Review permissions separately.
3. Install reviewed skills and browser dependencies. Preview sync and resolve
   conflicts before applying. Archive superseded copies outside discovery paths.
   Check plugin caches, name-based overrides and old hooks that inject prompts.
   Keep a native connector if it fills a real capability gap.
4. Help the user through account selection and consent one provider at a time.
   Keep API keys, tokens, authorization links and client JSON out of chat.
   Launch hidden-input helpers in the user's own terminal. Verify the selected
   OAuth registration and account before replacing a working sign-in.
5. Follow [the verification checklist](docs/verification.md). Finish the
   available checks even when a sign-in is blocked. Report what was tested,
   what remains unverified, and the next action that needs the user.

## Repository changes

Keep machine paths, personal defaults, account identifiers, inventories and
local exceptions out of this repo. Use synthetic fixtures and temporary
homes. Never run an apply test against the developer's actual profile.
Review the staged diff for private data. Run `python -m unittest discover -s tests`.
For browser changes run the visual suite and isolated smoke test in
[the browser guide](docs/browsers.md). Keep live signed-in tests separate.

Preserve dry runs, private backups, concurrent edit checks and idempotence.
Do not claim ownership of an imported entry for pruning. Never transfer
headers, environment variables or credentials to a changed endpoint.
Document behavior changes next to the command and include regression tests.
