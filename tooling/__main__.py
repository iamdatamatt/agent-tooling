"""Unified CLI entrypoint: python -m tooling <command>."""
from __future__ import annotations

import argparse
from pathlib import Path

from .manifest import REPO_ROOT


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo-root", type=Path, default=argparse.SUPPRESS)
    common.add_argument("--platform", choices=["win", "wsl", "mac", "linux"], default=argparse.SUPPRESS)
    common.add_argument("--home", type=Path, default=argparse.SUPPRESS)

    ap = argparse.ArgumentParser(prog="tooling", parents=[common], description="Cross-harness agent tooling manager.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("bootstrap", parents=[common], help="Create .venv and install Python dependencies.")
    b.add_argument("--upgrade", action="store_true")

    s = sub.add_parser("sync", parents=[common], help="Sync manifest MCPs and instructions across harnesses.")
    s.add_argument("--apply", action="store_true", help="Write changes (default is dry-run).")
    s.add_argument("--prune", action="store_true", help="Remove previously owned servers dropped from manifest.")
    s.add_argument("--skip-instructions", action="store_true")

    i = sub.add_parser("instructions", parents=[common], help="Render private desktop guidance.")
    i.add_argument("action", choices=["show", "copy"])
    i.add_argument("target", choices=["shared", "skydive", "claude-desktop"])

    desktop = sub.add_parser("desktop", parents=[common], help="Check and back up desktop and CLI settings.")
    desktop.add_argument("action", choices=["doctor", "backup", "sync"])
    desktop.add_argument("--live-skills", action="store_true", help="Check open desktop skill panels.")
    desktop.add_argument("--live", action="store_true", help="Check open ChatGPT desktop instruction fields.")
    desktop.add_argument("--compare", type=Path, help="Compare with a previous desktop inventory during backup.")
    desktop.add_argument("--schemas", action="store_true", help="Include options from public CLI schemas.")
    desktop.add_argument("--full-access", action="store_true", help="Compare against unrestricted CLI defaults.")
    desktop.add_argument("--apply", action="store_true", help="Apply requested CLI defaults to this user.")

    d = sub.add_parser("doctor", parents=[common], help="Check repo, harness config drift, auth, and servers.")
    d.add_argument("--quiet", action="store_true", help="Print one line only when drift is found.")
    d.add_argument("--verbose", action="store_true")
    d.add_argument("--live-skills", action="store_true", help="Probe local clients without a model turn.")
    d.add_argument("--live-mcps", choices=("codex", "claude"),
                   help="Check managed servers through a native client. May start local servers and contact providers.")
    d.add_argument("--smoke", action="store_true", help="Run stdio initialize + tools/list checks.")

    p = sub.add_parser("preflight", parents=[common], help="Run locally approved startup maintenance.")
    p.add_argument("--quiet", action="store_true", help="Only report issues requiring attention.")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="Preview using local files and existing Git refs.")
    mode.add_argument("--wait", action="store_true", help="Finish maintenance before returning.")
    mode.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--hook", choices=("codex", "claude"), help=argparse.SUPPRESS)

    a = sub.add_parser("auth", parents=[common], help="Authenticate local data sources.")
    asub = a.add_subparsers(dest="provider", required=True)
    slack = asub.add_parser("slack", help="Authorize read-only Slack access for this OS user.")
    slack.add_argument("--private", action="store_true", help="Include accessible private channels.")
    asub.add_parser("bing", help="Verify the Bing key or enter it privately in Terminal.")
    ag = asub.add_parser("google", parents=[common], help="Run Google OAuth flow for GA4/GSC and/or Workspace MCP.")
    ag.add_argument("--account", default="workspace")
    ag.add_argument("--client-secrets", default="")
    ag.add_argument("--preset", choices=["ga4_gsc", "workspace", "all"], default="ga4_gsc")

    h = sub.add_parser("hooks", parents=[common], help="Install or uninstall drift-check hooks.")
    h.add_argument("action", choices=["install", "uninstall"])
    h.add_argument("--apply", action="store_true")

    skills = sub.add_parser("skills", parents=[common], help="Manage locked GitHub skills.")
    skills.add_argument("action", choices=["status", "check", "diff", "update", "install"])
    skills.add_argument("source", nargs="?")
    skills.add_argument("--revision")
    skills.add_argument("--apply", action="store_true")
    skills.add_argument("--report", action="store_true")

    args = ap.parse_args(argv)

    # Child parsers must not replace options already parsed on the parent.
    if args.cmd == "auth" and (hasattr(args, "home") or hasattr(args, "repo_root")):
        if args.provider == "slack":
            ap.error("Slack sign-in uses the current user's home.")
        if args.provider == "bing":
            ap.error("Bing setup uses the current tooling checkout.")
        ap.error("For Google sign-in, set GOOGLE_TOKEN_DIR to select the account directory.")
    args.repo_root = getattr(args, "repo_root", REPO_ROOT).expanduser().resolve()
    args.home = getattr(args, "home", None)
    if args.home is not None:
        args.home = args.home.expanduser().resolve()
    args.platform = getattr(args, "platform", None)

    if args.cmd == "preflight":
        from .preflight import run

        return run(args)
    if args.cmd == "skills":
        import subprocess
        import yaml
        from .skills import run

        try:
            return run(args)
        except yaml.YAMLError:
            print("Skills stopped. Invalid YAML configuration.")
            return 2
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"Skills stopped. {exc}")
            return 2
    if args.cmd == "desktop":
        import subprocess
        import requests
        import yaml
        from .desktop import run_desktop
        from .manifest import detect_platform

        if (args.live or args.live_skills) and detect_platform() not in ("win", "wsl"):
            print("Desktop UI checks require Windows or WSL. Use desktop doctor for local files. "
                  "Verify account settings in the app separately.")
            return 1

        if args.live_skills and (args.action != "doctor" or args.home is not None):
            ap.error("Use desktop doctor --live-skills with the native user.")
        if (args.apply and args.action != "sync") or (args.action == "sync" and not args.full_access):
            ap.error("Use desktop sync --full-access [--apply] for permission changes.")
        if (args.live and args.action == "sync") or ((args.schemas or args.compare) and args.action != "backup"):
            ap.error("Use --live with doctor or backup and --schemas or --compare with backup.")
        if args.action == "backup" and args.full_access:
            ap.error("Backup records the current settings. Omit --full-access.")
        try:
            return run_desktop(args)
        except (ValueError, TypeError, OSError, yaml.YAMLError, subprocess.SubprocessError, requests.RequestException) as exc:
            print(f"Desktop {args.action} stopped ({type(exc).__name__}). Check settings and requested integrations.")
            return 1
    if args.cmd == "bootstrap":
        from .bootstrap import run_bootstrap

        return run_bootstrap(repo_root=args.repo_root, plat=args.platform, upgrade=args.upgrade)
    if args.cmd == "instructions":
        import subprocess
        from .manifest import detect_platform
        from .preferences import copy_text, preferences, render

        try:
            text = render(preferences(args.repo_root), args.target)
            if args.action == "show":
                print(text)
            else:
                copy_text(text, args.platform or detect_platform())
                print(f"Copied guidance for {args.target}.")
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            ap.error(str(exc))
        return 0
    if args.cmd == "sync":
        import subprocess
        import yaml
        from .sync import run_sync

        try:
            return run_sync(
                repo_root=args.repo_root,
                plat=args.platform,
                home=args.home,
                apply=args.apply,
                prune=args.prune,
                skip_instructions=args.skip_instructions,
            )
        except subprocess.SubprocessError as exc:
            # The message would repeat the full command, which can hold private connection details.
            print(f"Sync stopped. A client command failed ({type(exc).__name__}).")
            return 1
        except yaml.YAMLError:
            print("Sync stopped. Invalid YAML configuration.")
            return 1
        except (ValueError, OSError, RuntimeError) as exc:
            print(f"Sync stopped. {exc}")
            return 1
    if args.cmd == "doctor":
        from .doctor import run_doctor

        return run_doctor(
            repo_root=args.repo_root,
            plat=args.platform,
            home=args.home,
            quiet=args.quiet,
            verbose=args.verbose,
            smoke=args.smoke,
            live_skills=args.live_skills,
            live_mcps=args.live_mcps,
        )
    if args.cmd == "auth":
        if args.provider == "slack":
            from .slack import run_auth_slack

            return run_auth_slack(args.private)

        from .auth import run_auth_bing, run_auth_google

        if args.provider == "bing":
            return run_auth_bing(REPO_ROOT)

        if args.provider == "google":
            from .manifest import load_manifest

            expected = load_manifest(args.repo_root).get("google_client_id")
            return run_auth_google(account=args.account, client_secrets=args.client_secrets,
                                   preset=args.preset, expected_client=expected)
    if args.cmd == "hooks":
        from .hooks import run_hooks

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
