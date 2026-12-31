"""Quiet startup checks and opt-in maintenance for one native installation."""
from __future__ import annotations

from argparse import Namespace
from contextlib import nullcontext, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from filelock import FileLock, Timeout

from . import skills, sync
from .doctor import FETCH_TTL_SECONDS, _git_behind_count, _skill_git_scope, run_doctor
from .manifest import _find_git_root, detect_platform, load_manifest, local_settings, resolve_skill_sources
from .preferences import preferences, snapshot

DAY = 86400
ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, subprocess.SubprocessError)


def repositories(root, policy):
    """Paths and exact origins must both be set in the private manifest."""
    result = {}
    for item in policy.get("repositories", []):
        path = root if item["path"] == "." else Path(item["path"]).expanduser()
        origin = item["origin"]
        if not path.is_absolute() or not isinstance(origin, str) or not origin or path.resolve() in result:
            raise ValueError("Invalid preflight repository")
        result[path.resolve()] = origin
    return result


def fast_forward(path, origin, preview=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_OPTIONAL_LOCKS="0")

    def git(*args):
        return subprocess.run(["git", *args], cwd=path, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, check=True, timeout=30).stdout.strip()

    def eligible():
        git_dir = Path(git("rev-parse", "--absolute-git-dir"))
        return (Path(git("rev-parse", "--show-toplevel")).resolve() == path
                and git("remote", "get-url", "origin") == origin
                and git("branch", "--show-current") == "main"
                and git("rev-parse", "--symbolic-full-name", "@{u}") == "refs/remotes/origin/main"
                and not git("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")
                and not any((git_dir / name).exists()
                            for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                                         "rebase-merge", "rebase-apply", "BISECT_START")))

    if not eligible():
        return "review origin, branch or local changes"
    old = git("rev-parse", "HEAD")
    if not preview:
        git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "origin",
            "refs/heads/main:refs/remotes/origin/main")
    new = git("rev-parse", "refs/remotes/origin/main^{commit}")
    if new == old:
        return "current"
    if git("merge-base", old, new) != old:
        return "review diverged history"
    changed = git("diff", "--name-only", "--no-renames", "-z", old, new).split("\0")
    if any(Path(f).name in {"pyproject.toml", "uv.lock", "package.json", "package-lock.json",
                            "yarn.lock", "pnpm-lock.yaml", ".gitmodules", "manifest.local.yaml", ".env"}
           or Path(f).name.startswith("requirements") or f.startswith((".venv/", ".preflight/"))
           for f in changed):
        return "review dependency or local configuration changes"
    if preview:
        return "would fast-forward"
    if not eligible() or git("rev-parse", "HEAD") != old:
        return "checkout changed during fetch"
    git("merge", "--ff-only", "--no-overwrite-ignore", "--no-edit", new)
    if git("rev-parse", "HEAD") != new:
        return "verify checkout"
    return "updated"


def refresh_git(root, policy, manifest, home, plat, preview, changes, issues):
    trusted = repositories(root, policy)
    for path, origin in trusted.items():
        try:
            result = fast_forward(path, origin, preview)
        except ERRORS:
            # Git stderr and remote URLs can contain credentials.
            result = "Git update failed, check connectivity and credentials"
        if result in ("updated", "would fast-forward"):
            changes.append(f"{path.name} {result}")
        elif result != "current":
            issues.append(f"{path.name} needs attention ({result})")

    if preview:
        return
    # Preserve the existing path-scoped warnings for unlisted development repos.
    sources = resolve_skill_sources({**manifest, "skill_registry": None}, home, plat)
    checks = [(root, "tooling", None)]
    for key, source in sources.items():
        if path := source.get("repo_root"):
            checks.append((path, key, _skill_git_scope(path, source["path"])))
    for path, name, scope in checks:
        if path.resolve() not in trusted:
            dirty, behind, note = _git_behind_count(path, root / ".doctor-cache.json", scope=scope)
            if dirty or behind or (note and note != "not a git repo"):
                issues.append(f"Review {name} with tooling doctor")


def check_reviewed(path):
    """A developer may be editing the shared settings checkout on either host."""
    root = _find_git_root(path.parent)
    if not root:
        return
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    ref = "refs/remotes/origin/main:" + path.relative_to(root).as_posix()
    original = subprocess.run(["git", "cat-file", "blob", ref], cwd=root, env=env, check=True,
                              timeout=5, stdin=subprocess.DEVNULL, capture_output=True).stdout
    if original.replace(b"\r\n", b"\n") != path.read_bytes().replace(b"\r\n", b"\n"):
        raise ValueError("Review local settings edits before applying them")


def pins_to_install(manifest, home):
    if not manifest.get("skill_registry"):
        return []
    specs, pins, lock = skills.registry(manifest)
    needed = []
    for key, pin in pins.items():
        path = skills.base(home) / key
        if os.path.lexists(path):
            installed = skills.inventory(path)
            if installed == pin["hashes"]:
                continue
            receipt = path.with_suffix(".yaml")
            if (not receipt.is_file() or skills.read(receipt).get("hashes") != installed
                    or not installed.keys() <= pin["hashes"].keys()):
                raise ValueError("Edited or retired skills")
        needed.append((key, specs[key], pin))
    if needed:
        check_reviewed(Path(manifest["skill_registry"]).expanduser())
        check_reviewed(lock)
    return needed


def repair(root, manifest, home, plat, preview, changes, issues):
    """Never use broad sync --apply at startup. Only create links and refresh known blocks."""
    paths = sync.harness_paths(home, plat)
    sources = resolve_skill_sources(manifest, home, plat)
    actions, complete = sync.sync_skill_sources(sources, plat, False, missing_only=True)
    if not complete:
        issues.append("Review conflicting skill links with tooling sync")
    elif any("] LINK " in line for line in actions):
        if not preview:
            _, complete = sync.sync_skill_sources(sources, plat, True, missing_only=True)
            if not complete:
                raise ValueError("Skill links changed during repair")
        changes.append("skill links")
    state = sync.load_sync_state(root)
    prefs = preferences(root)
    safe = []
    for change in sync.instruction_changes(paths, manifest, root, plat, prefs, home):
        label, path, original, update = change
        if not update:
            continue
        expected = state.get("instruction_blocks", {}).get(sync._fingerprint(str(path)))
        if (not expected or not original or sync._is_link_or_junction(path)
                or sync.block_hash(original.decode("utf-8")) != expected):
            issues.append(f"Review {label} guidance with tooling sync")
            continue
        safe.append(change)
    if safe:
        if prefs:
            check_reviewed(Path(local_settings(root)["preferences_file"]).expanduser())
        if not preview:
            if prefs:
                snapshot(home or Path.home(), prefs)
            sync.sync_instructions(safe, apply=True)
            sync.remember_blocks(state, safe)
            sync.save_sync_state(state, root)
        changes.append("instructions")


def refresh_report(root, manifest, policy, home, plat, preview, changes, issues):
    if not manifest.get("skill_registry"):
        return
    report = skills.base(home) / skills.REPORT
    mode = policy.get("report", "auto")
    if mode not in ("auto", "shared", "scheduled"):
        raise ValueError("Invalid report mode")
    age = time.time() - report.stat().st_mtime if report.exists() else float("inf")
    due = not 0 <= age < (9 if mode == "scheduled" else 7) * DAY
    if mode == "shared" or report.is_symlink():
        if age > 9 * DAY:
            issues.append("Check the shared skill report and its scheduled writer")
            return
    elif due:
        if not preview:
            args = Namespace(action="check", source=None, report=True, apply=False, revision=None,
                             repo_root=root, home=home, platform=plat)
            with redirect_stdout(StringIO()):
                if skills.run(args) not in (0, 1):
                    raise ValueError("Skill report failed")
        changes.append("weekly check")


def review_notice(manifest, home, state, issues):
    report = skills.base(home) / skills.REPORT
    if report.exists() and 0 <= time.time() - report.stat().st_mtime < 9 * DAY \
            and (message := skills.report_issue(manifest, home)):
        # Deliver a candidate list once per report, never consume it in a worker.
        key = sync._fingerprint([report.stat().st_mtime_ns, message])
        if key != state.get("review"):
            issues.append(message)
            state["review"] = key


def start_worker(args):
    cmd = [sys.executable, "-I", "-c",
           "import sys; sys.path.insert(0, sys.argv.pop(1)); from tooling.__main__ import main; sys.exit(main())",
           str(args.repo_root), "preflight", "--worker", "--quiet"]
    if args.home:
        cmd.extend(("--home", str(args.home)))
    if args.platform:
        cmd.extend(("--platform", args.platform))
    options = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
               if os.name == "nt" else {"start_new_session": True})
    subprocess.Popen(cmd, cwd=args.repo_root, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)


def maintenance(args, policy, changes, issues):
    root, plat = args.repo_root, args.platform or detect_platform()
    home = args.home or Path.home()
    manifest = load_manifest(root)
    if manifest.get("skill_registry") != local_settings(root).get("skill_registry"):
        raise ValueError("Startup installation requires a private registry setting")
    refresh = args.worker or args.wait
    if refresh or args.preview:
        refresh_git(root, policy, manifest, home, plat, args.preview, changes, issues)
        manifest = load_manifest(root)
        if manifest.get("skill_registry") != local_settings(root).get("skill_registry"):
            raise ValueError("Review new registry")
        try:
            refresh_report(root, manifest, policy, home, plat, args.preview, changes, issues)
        except ERRORS:
            issues.append("Skill check failed. Verify network and Git access.")
    try:
        needed = pins_to_install(manifest, home)
        if needed and not refresh:
            if args.preview:
                changes.append("install reviewed skills")
            return True
        for key, spec, pin in needed:
            skills.install_pin(manifest, home, key, spec, pin, True)
            changes.append(f"skills {key}")
        lock = FileLock(str(root / sync.STATE_FILE) + ".lock", timeout=0)
        with nullcontext() if args.preview else lock:
            repair(root, manifest, args.home, plat, args.preview, changes, issues)
    except ERRORS:
        issues.append("Check locked skills and local edits with tooling sync")
    return False


def run_locked(args, policy, folder, changes, issues):
    cache = folder / "state.yaml"
    state = skills.read(cache) if cache.exists() else {}
    before = state.copy()
    elapsed = time.time() - state.get("checked", 0)
    due = not 0 <= elapsed < state.get("delay", FETCH_TTL_SECONDS)
    if args.worker and not due:
        return
    pending_install = False
    try:
        pending_install = maintenance(args, policy, changes, issues)
    except ERRORS:
        issues.append("Maintenance failed. Check tooling doctor and network access.")
    if args.preview:
        return

    if args.worker or args.wait:
        state["checked"] = time.time()
        state["issues"] = list(issues)
        state["delay"] = min(3600, 2 * state.get("delay", FETCH_TTL_SECONDS)) if issues else FETCH_TTL_SECONDS
    else:
        issues.extend(state.get("issues", []))
        if pending_install and not issues:
            # A sibling host can advance the shared lock during the fetch TTL.
            state["checked"] = 0
        if due or state.get("checked") == 0:
            start_worker(args)
    if changes:
        with (folder / "updates.log").open("a", encoding="utf-8") as log:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), ", ".join(changes), file=log)
    if args.worker:
        state["updated"] = bool(changes) or state.get("updated", False)
    else:
        if state.pop("updated", False):
            changes.append("background updates")
        try:
            review_notice(load_manifest(args.repo_root), args.home or Path.home(), state, issues)
        except ERRORS:
            issues.append("Check the skill registry and weekly report")
        with redirect_stdout(StringIO()) as result:
            status = run_doctor(args.repo_root, args.platform, args.home, quiet=True, local_only=True,
                                pending_install=pending_install)
        if status:
            issues.append(result.getvalue().strip().removeprefix("[agent-tooling] "))
    if state != before:
        skills.write(cache, state)


def run(args):
    root = args.repo_root
    changes, issues = [], []
    try:
        policy = local_settings(root).get("preflight", {})
        if policy.get("enabled") is not True:
            return run_doctor(root, args.platform, args.home, quiet=args.quiet)
        folder = root / ".preflight"
        if not args.preview:
            folder.mkdir(mode=0o700, exist_ok=True)
        lock = FileLock(folder / "run.lock", timeout=60 if args.wait or args.worker else 0)
        with nullcontext() if args.preview else lock:
            run_locked(args, policy, folder, changes, issues)
    except Timeout:
        if not args.wait:
            return 0
        issues.append("Another update is still running")
    except ERRORS:
        issues.append("Check preflight settings and local files")
    if args.worker:
        return int(bool(issues))
    message = ""
    if issues:
        message = "[agent-tooling] " + " | ".join(dict.fromkeys(issues))
    elif args.preview:
        message = "Preview: " + (", ".join(changes) or "current")
    elif changes and (not args.quiet or policy.get("notify") is True):
        message = "[agent-tooling] Tooling updated."
    if args.hook:
        output = {"systemMessage": message} if message else {}
        if args.hook == "claude" and changes:
            output["hookSpecificOutput"] = {"hookEventName": "SessionStart", "reloadSkills": True}
        if output:
            print(json.dumps(output))
    elif message:
        print(message)
    return int(bool(issues))
