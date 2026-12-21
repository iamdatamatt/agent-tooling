"""Launch pinned browser tools with local Node or Windows Node from WSL."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# MCP clients invoke this script by absolute path from arbitrary directories.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tooling.manifest import REPO_ROOT, detect_platform

MCP = "node_modules/@playwright/mcp/cli.js"
PLAYWRIGHT = "node_modules/playwright/cli.js"
INSTALL = "python -m tooling.visual install"


def _node(windows_interop: bool) -> str:
    name = "node.exe" if windows_interop else "node"
    binary = shutil.which(name)
    if not binary:
        raise RuntimeError(f"Install Node.js 22+ and put {name} on PATH.")
    return binary


def _path(path: Path, windows_interop: bool) -> str:
    absolute = str(path.expanduser().resolve())
    if not windows_interop:
        return absolute
    return subprocess.check_output(["wslpath", "-w", absolute], text=True).rstrip("\r\n")


def _node_args(root: Path, entry: str, windows_interop: bool, *, auto: bool = False) -> list[str]:
    visual = root / "visual"
    if not (visual / entry).is_file() or not (visual / "safe-env.cjs").is_file():
        raise RuntimeError(f"Visual tools missing. Run `{INSTALL}`.")
    preload = visual / ("auto-env.cjs" if auto else "safe-env.cjs")
    if not preload.is_file():
        raise RuntimeError("Missing automatic Chrome setup. See visual/README.md.")
    return [
        _node(windows_interop), "--require", _path(preload, windows_interop),
        _path(visual / entry, windows_interop),
    ]


def _without_overrides() -> dict[str, str]:
    # Node reads NODE_OPTIONS before the preload can restrict the environment.
    return {
        k: v for k, v in os.environ.items()
        if not k.upper().startswith(("NODE_", "PWTEST_", "PLAYWRIGHT_MCP_", "DEBUG"))
    }


def _browser_env(root: Path) -> dict[str, str]:
    keys = set(json.loads((root / "visual/env-keys.json").read_text(encoding="utf-8")))
    return {k: v for k, v in os.environ.items() if k.upper() in keys}


def _windows_temp() -> str:
    # Windows interop drains inherited stdin, which would swallow MCP messages.
    temp = subprocess.check_output(
        [_node(True), "-p", "require('os').tmpdir()"], stdin=subprocess.DEVNULL,
        text=True, timeout=10, env=_without_overrides(),
    ).rstrip("\r\n")
    return subprocess.check_output(["wslpath", "-u", temp], text=True).rstrip("\n")


@contextmanager
def _workdir(windows_interop: bool) -> Iterator[Path]:
    """Private working directory outside checked-out projects and client roots.

    Windows Node can crash loading packages when started from a WSL directory. MCP may
    also read and write files here, so never substitute a drive or home folder.
    """
    parent = _windows_temp() if windows_interop else None
    with tempfile.TemporaryDirectory(prefix="visual-mcp-", dir=parent) as work:
        yield Path(work)


def _check_node(windows_interop: bool) -> None:
    result = subprocess.run(
        [_node(windows_interop), "-p", "process.versions.node.split('.')[0]"],
        capture_output=True, text=True, timeout=10, check=True, env=_without_overrides(),
    )
    if int(result.stdout.strip()) < 22:
        raise RuntimeError("Node.js 22+ required for visual tools.")


def _install(root: Path, plat: str) -> None:
    npm = shutil.which("npm.cmd" if plat == "win" else "npm")
    if not npm:
        raise RuntimeError("Install npm alongside Node.js.")
    _check_node(False)
    work = root / "visual"
    env = _without_overrides()
    subprocess.run([npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=work, env=env, check=True)
    # MCP and the public API may depend on different Chromium revisions.
    for entry, args in ((PLAYWRIGHT, ["install", "chromium"]), (MCP, ["install-browser", "chromium", "--no-shell"])):
        subprocess.run([_node(False), str(work / entry), *args], cwd=work, env=env, check=True)
    if plat == "wsl":
        _check_node(True)
        subprocess.run(
            [_node(True), _path(work / PLAYWRIGHT, True), "install", "ffmpeg"],
            cwd=work, env=env, check=True,
        )


def visual_issues(root: Path, plat: str, modes: set[str], *, probe: bool) -> list[str]:
    """Detect incomplete installs without attaching to a browser or reading profiles."""
    issues = []
    visual = root / "visual"
    try:
        deps = json.loads((visual / "package.json").read_text(encoding="utf-8"))["dependencies"]
        if not all((visual / item).is_file() for item in (MCP, PLAYWRIGHT, "safe-env.cjs", "env-keys.json", "audit.mjs")):
            raise ValueError
        for name, version in deps.items():
            installed = visual / "node_modules" / name / "package.json"
            if json.loads(installed.read_text(encoding="utf-8"))["version"] != version:
                raise ValueError
    except (KeyError, ValueError, TypeError, OSError, AttributeError):
        issues.append(f"visual dependencies missing or stale (run `{INSTALL}`)")
    use_windows = plat == "wsl" and "chrome" in modes
    for windows in ([False, True] if use_windows else [False]):
        try:
            _node(windows)
            if probe:
                _check_node(windows)
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError):
            label = "Windows Node.js (node.exe)" if windows else "Node.js"
            issues.append(f"missing or incompatible {label} 22+ for visual tools")
    return issues


def _mcp(root: Path, plat: str, mode: str, profile: str, *, auto: bool = False) -> int:
    windows = plat == "wsl" and mode == "chrome"
    cmd = _node_args(root, MCP, windows, auto=auto)
    cmd.extend([
        "--caps", "vision", "--no-webmcp", "--codegen", "none", "--ignore-roots",
        "--console-level", "error", "--redact-url-params", "access_token,token,code,key,api_key",
        "--idle-timeout", "900000",
    ])
    if mode == "chrome":
        if not re.fullmatch(r"Default|Profile [0-9]+", profile):
            raise RuntimeError("Choose Default or Profile N.")
        cmd.extend(["--extension", "--browser", "chrome", "--profile-dir-name", profile,
                    "--cdp-timeout", "90000", "--session-name", "Visual review"])
    else:
        cmd.extend(["--browser", "chromium", "--headless", "--isolated", "--block-service-workers"])
    with _workdir(windows) as work:
        cmd.extend(["--output-dir", _path(work, windows)])
        return subprocess.run(cmd, cwd=work, env=_browser_env(root)).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("plan", nargs="?", help="Path to a review plan, or 'install' for dependencies")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--chrome", action="store_true", help="Use Chrome for a recorded walkthrough.")
    parser.add_argument("--auto", action="store_true", help="Use local automatic Chrome setup (Windows or WSL).")
    parser.add_argument("--mcp", choices=["isolated", "chrome"], help="Run Playwright MCP on stdio")
    parser.add_argument("--profile-dir-name", default="Default", help="Chrome MCP profile directory")
    args = parser.parse_args(argv)
    plat = detect_platform()
    if args.auto and (plat not in {"win", "wsl"} or not (args.chrome or args.mcp == "chrome")):
        parser.error("--auto requires --chrome or --mcp chrome on Windows or WSL.")
    try:
        if args.mcp:
            if args.plan or args.out or args.chrome:
                parser.error("MCP does not accept review plans, --out or --chrome.")
            return _mcp(REPO_ROOT, plat, args.mcp, args.profile_dir_name, auto=args.auto)
        if args.profile_dir_name != "Default":
            parser.error("Configure the profile in the plan for recorded walkthroughs.")
        if args.plan == "install":
            if args.out or args.chrome:
                parser.error("install takes no other arguments.")
            _install(REPO_ROOT, plat)
            return 0
        if not args.plan or not args.out:
            parser.error("Specify a plan and --out directory.")
        windows = args.chrome and plat == "wsl"
        cmd = _node_args(REPO_ROOT, "audit.mjs", windows, auto=args.auto)
        cmd.extend([_path(Path(args.plan), windows), "--out", _path(args.out, windows)])
        if args.chrome:
            cmd.append("--chrome")
        if args.auto:
            cmd.append("--auto")
        if not windows:
            return subprocess.run(cmd, env=_browser_env(REPO_ROOT)).returncode
        with _workdir(True) as work:
            return subprocess.run(cmd, cwd=work, env=_browser_env(REPO_ROOT)).returncode
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
    except (OSError, subprocess.SubprocessError, ValueError):
        print("Visual launcher failed. Verify Node, npm, WSL interop and installation.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
