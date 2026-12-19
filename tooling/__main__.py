"""Unified CLI entrypoint: python -m tooling <command>."""
from __future__ import annotations

import argparse
from pathlib import Path

from .auth import run_auth_google
from .bootstrap import run_bootstrap
from .doctor import run_doctor
from .hooks import run_hooks
from .manifest import REPO_ROOT
from .sync import run_sync


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    common.add_argument("--platform", choices=["win", "wsl", "mac", "linux"], default=None)
    common.add_argument("--home", type=Path, default=None)

    ap = argparse.ArgumentParser(prog="tooling", parents=[common], description="Cross-harness agent tooling manager.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("bootstrap", parents=[common], help="Create .venv and install Python dependencies.")
    b.add_argument("--upgrade", action="store_true")

    s = sub.add_parser("sync", parents=[common], help="Sync manifest MCPs and instructions across harnesses.")
    s.add_argument("--apply", action="store_true", help="Write changes (default is dry-run).")
    s.add_argument("--prune", action="store_true", help="Remove previously owned servers dropped from manifest.")
    s.add_argument("--skip-instructions", action="store_true")

    d = sub.add_parser("doctor", parents=[common], help="Check repo, harness config drift, auth, and servers.")
    d.add_argument("--quiet", action="store_true", help="Print one line only when drift is found.")
    d.add_argument("--verbose", action="store_true")
    d.add_argument("--smoke", action="store_true", help="Run stdio initialize + tools/list checks.")

    a = sub.add_parser("auth", parents=[common], help="Authenticate local data sources.")
    asub = a.add_subparsers(dest="provider", required=True)
    ag = asub.add_parser("google", parents=[common], help="Run Google OAuth flow for GA4/GSC and/or Workspace MCP.")
    ag.add_argument("--account", default="workspace")
    ag.add_argument("--client-secrets", default="")
    ag.add_argument("--preset", choices=["ga4_gsc", "workspace", "all"], default="ga4_gsc")

    h = sub.add_parser("hooks", parents=[common], help="Install or uninstall drift-check hooks.")
    h.add_argument("action", choices=["install", "uninstall"])
    h.add_argument("--apply", action="store_true")

    args = ap.parse_args(argv)

    if args.cmd == "bootstrap":
        return run_bootstrap(repo_root=args.repo_root, plat=args.platform, upgrade=args.upgrade)
    if args.cmd == "sync":
        return run_sync(
            repo_root=args.repo_root,
            plat=args.platform,
            home=args.home,
            apply=args.apply,
            prune=args.prune,
            skip_instructions=args.skip_instructions,
        )
    if args.cmd == "doctor":
        return run_doctor(
            repo_root=args.repo_root,
            plat=args.platform,
            home=args.home,
            quiet=args.quiet,
            verbose=args.verbose,
            smoke=args.smoke,
        )
    if args.cmd == "auth":
        if args.provider == "google":
            return run_auth_google(account=args.account, client_secrets=args.client_secrets, preset=args.preset)
    if args.cmd == "hooks":
        return run_hooks(
            action=args.action,
            repo_root=args.repo_root,
            plat=args.platform,
            home=args.home,
            apply=args.apply,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
