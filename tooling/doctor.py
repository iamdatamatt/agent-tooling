"""Drift, auth, and smoke-test checker across repo and harnesses."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
import tomllib
from pathlib import Path
from typing import Any

import yaml

from .manifest import REPO_ROOT, detect_platform, load_env_file, load_manifest, resolve_mcps, venv_python
from .sync import _find_matching_server, _mcp_matches, harness_paths, load_sync_state

CACHE_FILE = ".doctor-cache.json"
FETCH_TTL_SECONDS = 300


def _git_behind_count(repo_root: Path) -> tuple[bool, int, str]:
    """Return (dirty, commits_behind, note). Uses cached fetch every 5 minutes."""
    if not (repo_root / ".git").exists():
        return False, 0, "not a git repo"

    dirty_r = subprocess.run(
        ["git", "-C", str(repo_root), "status", "--porcelain"],
        capture_output=True,
        text=True,
        timeout=3,
    )
    dirty = bool(dirty_r.stdout.strip())

    cache_path = repo_root / CACHE_FILE
    now = time.time()
    last_fetch = 0.0
    if cache_path.exists():
        try:
            last_fetch = float(json.loads(cache_path.read_text(encoding="utf-8")).get("last_fetch", 0))
        except Exception:
            last_fetch = 0.0

    if now - last_fetch > FETCH_TTL_SECONDS:
        try:
            subprocess.run(
                ["git", "-C", str(repo_root), "fetch", "--quiet", "origin"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            cache_path.write_text(json.dumps({"last_fetch": now}), encoding="utf-8")
        except Exception:
            pass

    rev = subprocess.run(
        ["git", "-C", str(repo_root), "rev-list", "--count", "HEAD..@{u}"],
        capture_output=True,
        text=True,
        timeout=3,
    )
    behind = int(rev.stdout.strip()) if rev.returncode == 0 and rev.stdout.strip().isdigit() else 0
    return dirty, behind, ""


def _read_harness_servers(name: str, path: Path) -> tuple[bool, dict[str, dict[str, Any]]]:
    if not path.exists():
        return False, {}
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return True, {}
    if name in ("claude", "agy"):
        data = json.loads(raw)
        return True, data.get("mcpServers") or {}
    if name == "codex":
        data = tomllib.loads(raw)
        return True, data.get("mcp_servers") or {}
    if name == "hermes":
        data = yaml.safe_load(raw) or {}
        return True, data.get("mcp_servers") or {}
    return False, {}


async def _smoke_test_stdio(command: str, args: list[str]) -> tuple[bool, str]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=command, args=args)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            return True, f"{len(tools.tools)} tools"


def _check_auth(auth_spec: str | None, env_map: dict[str, str], home: Path) -> tuple[str | None, str | None]:
    """Return (error_issue, info_note)."""
    if not auth_spec:
        return None, None
    if auth_spec == "oauth":
        return None, "requires one-time OAuth login per harness"
    if auth_spec.startswith("env:"):
        var = auth_spec.split(":", 1)[1]
        val = os.environ.get(var) or env_map.get(var, "")
        if not val:
            return f"missing {var} in env or .env", None
        return None, None
    if auth_spec == "google_oauth":
        base = Path(os.environ["GOOGLE_TOKEN_DIR"]) if os.environ.get("GOOGLE_TOKEN_DIR") else (home / ".config" / "agent-tooling" / "google")
        tokens = sorted(base.glob("*/google_token.json")) if base.exists() else []
        if not tokens:
            return "Google OAuth not configured; run `python -m tooling auth google`", None
        names = ", ".join(t.parent.name for t in tokens)
        return None, f"{len(tokens)} account(s): {names}"
    return None, None


def _check_cli_entry(item: dict[str, Any], check_auth: bool) -> tuple[str | None, str | None]:
    """Check CLI presence and optionally auth. Returns (issue, info)."""
    name = str(item.get("name", "")).strip()
    if not name:
        return None, None
    required = bool(item.get("required", True))
    exe = shutil.which(name)
    if not exe:
        msg = f"cli `{name}` not found on PATH"
        return (msg, None) if required else (None, msg)

    auth_cmd = item.get("auth_cmd")
    if not check_auth or not auth_cmd:
        return None, f"cli `{name}`: ok"

    try:
        r = subprocess.run(
            [exe, *(str(a) for a in auth_cmd)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.TimeoutExpired:
        return f"cli `{name}` auth check timed out", None
    except Exception as exc:
        return f"cli `{name}` auth check error: {exc}", None

    if r.returncode != 0:
        return f"cli `{name}` not authenticated", None
    if item.get("auth_expect_output") and not (r.stdout or "").strip():
        return f"cli `{name}` has no active account", None
    return None, f"cli `{name}`: authenticated"


def run_doctor(
    repo_root: Path = REPO_ROOT,
    plat: str | None = None,
    home: Path | None = None,
    quiet: bool = False,
    verbose: bool = False,
    smoke: bool = False,
) -> int:
    plat = plat or detect_platform()
    home = home or Path.home()
    manifest = load_manifest(repo_root)
    mcps = resolve_mcps(manifest, repo_root=repo_root, plat=plat)
    paths = harness_paths(home, plat)
    env_map = load_env_file(repo_root)
    state = load_sync_state(repo_root)

    issues: list[str] = []
    infos: list[str] = []

    # 1. Repo state
    dirty, behind, git_note = _git_behind_count(repo_root)
    if dirty:
        issues.append("repo has uncommitted changes")
    if behind > 0:
        issues.append(f"repo is {behind} commit(s) behind origin (git pull && sync)")
    if git_note and verbose:
        infos.append(f"git: {git_note}")

    # 2. Venv check
    py = venv_python(repo_root, plat)
    if not py.exists():
        issues.append(f"missing .venv ({py}); run `python -m tooling bootstrap`")

    # 3. Harness config drift
    for h_name, h_path in paths.items():
        present, servers = _read_harness_servers(h_name, h_path)
        if not present:
            if h_name != "hermes" and verbose:
                infos.append(f"{h_name}: config not found ({h_path})")
            continue
        matched_keys: set[str] = set()
        for mcp_name, spec in mcps.items():
            matched_name, cur = _find_matching_server(servers, mcp_name, spec)
            if cur is None:
                issues.append(f"{h_name}: missing {mcp_name}")
            elif not _mcp_matches(cur, spec):
                issues.append(f"{h_name}: {mcp_name} config drifted")
            elif matched_name:
                matched_keys.add(matched_name)
        extras = sorted(set(servers.keys()) - matched_keys - set(mcps.keys()))
        if extras and verbose:
            infos.append(f"{h_name}: unmanaged servers: {', '.join(extras)}")

    # 4. Auth checks (presence only, never print secrets)
    for mcp_name, spec in mcps.items():
        err, note = _check_auth(spec.get("auth_check"), env_map, home)
        if err:
            issues.append(f"{mcp_name}: {err}")
        elif note and verbose:
            infos.append(f"{mcp_name}: {note}")

    # 5. CLI presence & optional auth checks
    clis = (manifest.get("instructions") or {}).get("clis") or []
    run_cli_auth = verbose or smoke
    for cli_item in clis:
        cli_err, cli_info = _check_cli_entry(cli_item, check_auth=run_cli_auth)
        if cli_err:
            issues.append(cli_err)
        elif cli_info and verbose:
            infos.append(cli_info)

    # 6. Optional live stdio smoke test
    if smoke and py.exists():
        for mcp_name, spec in mcps.items():
            if spec["transport"] != "stdio":
                continue
            try:
                ok, detail = asyncio.run(asyncio.wait_for(_smoke_test_stdio(spec["command"], spec["args"]), timeout=10))
                if verbose and ok:
                    infos.append(f"smoke {mcp_name}: ok ({detail})")
            except Exception as exc:
                issues.append(f"smoke {mcp_name} failed: {exc}")

    if verbose and state.get("last_sync"):
        infos.append(f"last sync: {state['last_sync']}")

    if quiet:
        if issues:
            print(f"[agent-tooling] DRIFT ({len(issues)}): " + "; ".join(issues[:3]))
            return 1
        return 0

    if not issues:
        print(f"OK: all {len(mcps)} manifest server(s) in sync (platform={plat}).")
    else:
        print(f"WARN: {len(issues)} issue(s) found:")
        for i in issues:
            print(f"  - {i}")
    for info in infos:
        print(f"  [info] {info}")
    return 1 if issues else 0
