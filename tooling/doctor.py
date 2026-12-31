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

from servers.local_env import load_env_file, token_base_dir

from .manifest import REPO_ROOT, detect_platform, discover_skills, load_manifest, project_python_command, resolve_mcps, resolve_skill_sources, venv_python
from .preferences import preferences
from .sync import (_fingerprint, instruction_changes, _find_matching_server, _is_link_or_junction,
                   _mcp_matches, _norm_dir, external_dirs, harness_paths, load_sync_state)

CACHE_FILE = ".doctor-cache.json"
FETCH_TTL_SECONDS = 300


def _skill_git_scope(repo_root: Path, skills: Path) -> str | None:
    """Include sibling scripts and templates for plugins/<name>/skills installs."""
    if skills.name == "skills" and skills.parent.parent == repo_root / "plugins":
        return skills.parent.relative_to(repo_root).as_posix()
    return None


def _git_behind_count(
    repo_root: Path, cache_path: Path | None = None,
    *, scope: str | None = None, infos: list[str] | None = None,
) -> tuple[bool, int, str]:
    """Return (dirty, commits_behind, note). Uses cached fetch every 5 minutes."""
    if not (repo_root / ".git").exists():
        return False, 0, "not a git repo"

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=3, check=True,
        )
        return result.stdout.strip()

    def failure(step: str, exc: Exception) -> str:
        # Git stderr can contain authenticated URLs.
        if isinstance(exc, subprocess.TimeoutExpired):
            return f"{step} timed out after 3 seconds"
        if isinstance(exc, subprocess.CalledProcessError):
            return f"{step} failed (Git exit {exc.returncode})"
        return f"{step} failed ({type(exc).__name__})"

    cache = cache_path or repo_root / CACHE_FILE
    # Plugin paths share one checkout. Never store paths or authenticated URLs.
    try:
        cache_key = "fetch:" + _fingerprint([_norm_dir(repo_root), git("remote", "get-url", "origin")])
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        return False, 0, failure("Git origin lookup", exc)
    now = time.time()
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        last_fetch = float(data.get(cache_key, 0))
    except (OSError, ValueError, TypeError, AttributeError):
        data, last_fetch = {}, 0.0

    dirty = False
    step = "Git status"
    try:
        paths = ("--", f":(literal){scope}") if scope else ()
        dirty = bool(git("status", "--porcelain", *paths))
        if not 0 <= now - last_fetch <= FETCH_TTL_SECONDS:
            step = "Git fetch origin"
            git("fetch", "--quiet", "origin")
            data[cache_key] = now
            try:
                cache.write_text(json.dumps(data), encoding="utf-8")
            except OSError:
                pass  # The next check can fetch again.
        target = "@{u}"
        label = "upstream"
        step = "Git upstream comparison"
        try:
            behind = int(git("rev-list", "--count", f"HEAD..{target}", *paths))
        except subprocess.CalledProcessError:
            if not scope:
                raise
            # Only substitute main for a configured remote ref that is gone.
            step = "Git current branch lookup"
            branch = git("symbolic-ref", "HEAD")
            step = "Git upstream lookup"
            upstream = git("for-each-ref", "--format=%(upstream)", branch)
            if not upstream:
                return dirty, 0, "current branch has no configured upstream"
            if not upstream.startswith("refs/remotes/origin/"):
                step = "Git upstream comparison"
                raise
            step = "Git upstream ref check"
            try:
                git("show-ref", "--verify", "--quiet", upstream)
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 1:
                    raise
            else:
                step = "Git upstream comparison"
                raise
            target = "refs/remotes/origin/main"
            label = "origin/main"
            step = "Git origin/main comparison after upstream disappeared"
            behind = int(git("rev-list", "--count", f"HEAD..{target}", *paths))
            if infos is not None:
                infos.append(f"{scope}: tracked branch is gone, comparing against {label}")
        if scope and infos is not None:
            try:
                status = "uncommitted changes" if git("status", "--porcelain") else "clean"
                total = int(git("rev-list", "--count", f"HEAD..{target}"))
                infos.append(f"{scope}: {behind} incoming commit(s), full repo: {total} behind {label}, {status}")
            except (subprocess.SubprocessError, OSError, ValueError):
                infos.append(f"{scope}: full repository status unavailable")
        return dirty, behind, ""
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        return dirty, 0, failure(step, exc)


def _read_harness_servers(name: str, path: Path) -> tuple[dict[str, Any], set[str] | None]:
    raw = path.read_text(encoding="utf-8")
    parse = {"codex": tomllib.loads, "hermes": yaml.safe_load}.get(name, json.loads)
    data = parse(raw) if raw.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("Invalid configuration")
    servers = data.get("mcpServers" if name in ("claude", "agy") else "mcp_servers", {})
    if not isinstance(servers, dict) or not all(
        isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("args", []), list)
        for k, v in servers.items()
    ):
        raise ValueError("Invalid server mapping")
    dirs = None
    if name == "hermes":
        dirs = {_norm_dir(p) for p in external_dirs(data.get("skills", {}))}
    return servers, dirs


async def _smoke_test_stdio(command: str, args: list[str]) -> tuple[bool, str]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=command, args=args)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            return True, f"{len(tools.tools)} tools"


def _check_auth(
    auth_spec: str | None, env_map: dict[str, str], home: Path, repo_root: Path = REPO_ROOT,
    preset: str = "ga4_gsc", expected_client: str | None = None,
) -> tuple[str | None, str | None]:
    """Return (error_issue, info_note)."""
    if not auth_spec:
        return None, None
    if auth_spec == "oauth":
        return None, "requires one-time OAuth login per harness"
    if auth_spec.startswith("env:"):
        var = auth_spec.split(":", 1)[1]
        val = os.environ.get(var, "").strip() or env_map.get(var, "")
        if not val:
            return f"missing {var} in env or .env", None
        return None, None
    if auth_spec == "slack_oauth":
        from servers.slack_credentials import HINT, token_path

        try:
            path = token_path(home)
            if not path.is_symlink() and not path.parent.is_symlink():
                grant = json.loads(path.read_text(encoding="utf-8"))
                if (grant.get("access_token") and grant.get("team") and grant.get("user")
                        and (grant.get("expires", float("inf")) > time.time() or
                             (grant.get("refresh_token") and grant.get("client_secret")))):
                    return None, "Slack grant present (offline check)"
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return HINT, None
    if auth_spec == "google_oauth":
        base = token_base_dir(repo_root, home)
        tokens = [
            p for p in base.glob("*/google_token.json")
            if not p.parent.is_symlink() and not p.is_symlink() and p.is_file()
        ]
        if not tokens:
            if preset == "all":
                return ("Google OAuth not configured. For a shared login, run `python -m tooling auth google "
                        "--preset all --client-secrets <path>`. For separate logins, run the same command twice "
                        "using --preset ga4_gsc --account <data-name> and --preset workspace --account "
                        "<workspace-name> with distinct names.", None)
            return (f"Google OAuth not configured. Run `python -m tooling auth google "
                    f"--preset {preset} --client-secrets <path>`", None)
        if expected_client:
            for path in tokens:
                try:
                    saved = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    return "Cannot read Google OAuth credentials.", None
                if not isinstance(saved, dict) or saved.get("client_id") != expected_client:
                    return "Saved Google OAuth client differs from google_client_id. Sign in with the configured client.", None
        return None, f"{len(tokens)} account(s) configured"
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

    command = [exe, *(str(a) for a in auth_cmd)]
    if name == "gcloud" and detect_platform() == "wsl" and exe.startswith("/mnt/") and shutil.which("gcloud.cmd"):
        # A Windows SDK also exposes a Unix launcher, which would use a different credential store.
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                   'Set-Location $HOME; gcloud.cmd auth list "--filter=status:ACTIVE" "--format=value(account)"; exit $LASTEXITCODE']
    try:
        r = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.TimeoutExpired:
        return f"cli `{name}` auth check timed out", None
    except Exception:
        return f"cli `{name}` auth check error", None

    if r.returncode != 0:
        return f"cli `{name}` not authenticated", None
    # cf auth whoami exits successfully even when no user is signed in.
    if name == "cf" and auth_cmd == ["auth", "whoami"]:
        try:
            status = json.loads(r.stdout)
        except (ValueError, TypeError):
            status = None
        if not isinstance(status, dict) or not isinstance(status.get("authenticated"), bool):
            return "cli `cf` returned an unknown auth status", None
        if not status["authenticated"]:
            return "cli `cf` not authenticated", None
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
    live_skills: bool = False,
    live_mcps: str | None = None,
    local_only: bool = False,
    pending_install: bool = False,
) -> int:
    plat = plat or detect_platform()
    explicit_home = home
    paths = harness_paths(home, plat)
    home = home or Path.home()
    try:
        manifest = load_manifest(repo_root)
        mcps = resolve_mcps(manifest, repo_root=repo_root, plat=plat)
    except ValueError as exc:
        print(f"Doctor stopped. {exc}")
        return 1
    env_map = load_env_file(repo_root)
    state = load_sync_state(repo_root)

    issues: list[str] = []
    infos: list[str] = []

    # 1. Repo state
    dirty, behind, git_note = (False, 0, "") if local_only else _git_behind_count(repo_root)
    if dirty:
        issues.append("repo has uncommitted changes")
    if behind > 0:
        issues.append(
            f"repo is {behind} commit(s) behind origin "
            f"(run `git pull`, then preview with `{project_python_command(plat)} -m tooling sync` from the repo)"
        )
    if git_note and git_note != "not a git repo":
        issues.append(git_note)
    elif git_note and verbose:
        infos.append(f"git: {git_note}")

    # 2. Venv check
    py = venv_python(repo_root, plat)
    if not py.exists():
        issues.append(f"missing .venv ({py}); run `python -m tooling bootstrap`")

    visual_modes = {
        spec["args"][2] for spec in mcps.values()
        if spec.get("args", [])[:2] == [str(repo_root / "tooling/visual.py"), "--mcp"]
        and len(spec["args"]) >= 3
    }
    if visual_modes:
        from .visual import visual_issues

        issues.extend(visual_issues(repo_root, plat, visual_modes, probe=verbose or smoke))
        if verbose and "chrome" in visual_modes:
            infos.append("playwright-chrome: connect manually on first tool use. Smoke only lists tools.")

    # 3. Harness config drift
    hermes_ext_norm = None
    from .sync import skill_profiles
    disabled = manifest.get("disabled_clients", [])
    checks = {k: v for k, v in paths.items() if k not in disabled}
    try:
        for name, config in skill_profiles(manifest, paths["hermes"], "hermes_mcp_profiles").items():
            checks[f"hermes/{name}"] = config
    except ValueError as exc:
        issues.append(str(exc))
    live_names = {}
    for h_name, h_path in checks.items():
        kind = h_name.split("/")[0]
        try:
            servers, external_dirs = _read_harness_servers(kind, h_path)
            if h_name == "hermes":
                hermes_ext_norm = external_dirs
        except FileNotFoundError:
            if "/" in h_name:
                issues.append(f"{h_name}: missing profile")
            elif state.get("managed", {}).get(_fingerprint(_norm_dir(h_path))):
                issues.append(f"{h_name}: previously managed configuration missing")
            if h_name != "hermes" and verbose:
                infos.append(f"{h_name}: config not found ({h_path})")
            continue
        except (OSError, ValueError, TypeError, yaml.YAMLError, RuntimeError):
            issues.append(f"{h_name}: unreadable or invalid configuration")
            continue
        if verbose and kind == "hermes":
            for name, server in servers.items():
                if server.get("auth") == "oauth" and name in mcps and not (h_path.parent / "mcp-tokens" / (name + ".json")).is_file():
                    infos.append(f"{h_name}: {name} has no profile-local OAuth file. Verify sign-in.")
        matched_keys: set[str] = set()
        for mcp_name, spec in mcps.items():
            matched_name, cur = _find_matching_server(servers, mcp_name, spec, hermes=kind == "hermes")
            if cur is None:
                issues.append(f"{h_name}: missing {mcp_name}")
            elif not _mcp_matches(cur, spec, hermes=kind == "hermes"):
                issues.append(f"{h_name}: {mcp_name} config drifted")
            elif cur.get("enabled") is False or cur.get("disabled") is True:
                issues.append(f"{h_name}: {mcp_name} disabled")
            elif matched_name:
                matched_keys.add(matched_name)
                if h_name == live_mcps:
                    live_names[mcp_name] = matched_name
                if matched_name != mcp_name and spec.get("canonical_name"):
                    issues.append(f"{h_name}: rename {matched_name} to {mcp_name} (preview sync)")
                duplicates = [n for n, cfg in servers.items() if n != matched_name
                              and cfg.get("enabled") is not False and not cfg.get("disabled")
                              and _mcp_matches(cfg, spec)]
                if duplicates:
                    issues.append(f"{h_name}: duplicate {mcp_name} via {', '.join(duplicates)}")
        extras = servers.keys() - matched_keys - mcps.keys()
        active = sorted(k for k in extras if servers[k].get("enabled") is not False and not servers[k].get("disabled"))
        app_managed = set(active).intersection(manifest.get("codex_app_managed_mcps", [])) if kind == "codex" else set()
        if app_managed:
            infos.append(f"{h_name}: app-managed MCPs excluded from sync: {', '.join(sorted(app_managed))}")
        review = sorted(set(active) - app_managed)
        if review:
            infos.append(f"{h_name}: review local MCPs for sharing or retirement: {', '.join(review)}")
        if verbose and extras - set(active):
            infos.append(f"{h_name}: disabled local MCPs: {', '.join(sorted(extras - set(active)))}")

    if live_mcps:
        from .live_mcps import check
        if explicit_home is not None or plat != detect_platform() or live_mcps not in ("codex", "claude"):
            issues.append("Live MCP checks require a native Codex or Claude installation")
        elif live_names.keys() != mcps.keys() or not live_names:
            issues.append(f"{live_mcps}: fix missing, disabled or changed servers before live discovery")
        else:
            try:
                failures, summary = check(live_mcps, live_names, home)
                issues.extend(failures)
                infos.extend(summary)
            except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
                issues.append(f"{live_mcps}: live MCP discovery failed ({type(exc).__name__})")

    try:
        prefs = preferences(repo_root)
        for label, path, _, update in instruction_changes(paths, manifest, repo_root, plat, prefs, explicit_home):
            managed = _fingerprint(str(path)) in state.get("instruction_paths", [])
            if update is not None and (prefs or managed or path.exists()):
                issues.append(f"{label}: instruction drift ({path})")
    except (ValueError, OSError):
        issues.append("check private preferences and managed instruction files")

    if manifest.get("check_full_access") is True:
        from .desktop import changes
        try:
            for name, _, _, diff in changes(explicit_home, plat, disabled):
                issues.append(f"{name}: access default differs ({', '.join(diff)})")
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            issues.append("cannot check access defaults")

    # 4. Both Google services use the same account directory.
    google = [name for name, cfg in mcps.items() if cfg.get("auth_check") == "google_oauth"]
    for mcp_name, spec in mcps.items():
        preset = "ga4_gsc"
        if mcp_name in google:
            if mcp_name != google[0]:
                continue
            if "google_workspace" in google:
                preset = "all" if len(google) > 1 else "workspace"
            mcp_name = ", ".join(google)
        err, note = _check_auth(spec.get("auth_check"), env_map, home, repo_root, preset,
                                manifest.get("google_client_id"))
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

    # 5b. Local/private skill sources (from manifest.local.yaml or manifest.yaml)
    try:
        from .skills import report_issue
        # A verified older installation is expected while the worker fetches
        # a new pin. Continue checking authentication and unrelated sources.
        source_manifest = {**manifest, "skill_registry": None} if pending_install else manifest
        skill_sources = resolve_skill_sources(source_manifest, home=home, plat=plat)
        if not local_only and (issue := report_issue(manifest, home)):
            issues.append(issue)
        for profile, config in skill_profiles(manifest, paths["hermes"]).items():
            _, dirs = _read_harness_servers("hermes", config)
            for key, src in skill_sources.items():
                if src.get("locked") and _norm_dir(src["path"]) not in dirs:
                    issues.append(f"Hermes/{profile}: missing external_dir for {key}")
    except yaml.YAMLError:
        issues.append("Invalid YAML in the skill registry or profile.")
        skill_sources = {}
    except (OSError, ValueError) as exc:
        issues.append(f"Skill registry error: {exc}")
        skill_sources = {}
    cache_file = repo_root / CACHE_FILE
    for src_name, src in skill_sources.items():
        src_path: Path = src["path"]
        if not src_path.is_dir():
            issues.append(f"skill_source `{src_name}`: missing path ({src_path})")
            continue
        src_repo: Path | None = src.get("repo_root")
        if src_repo is not None and not local_only:
            _s_dirty, s_behind, _s_note = _git_behind_count(
                src_repo,
                cache_path=cache_file,
                scope=_skill_git_scope(src_repo, src_path),
                infos=infos if verbose else None,
            )
            if _s_dirty:
                issues.append(f"skill_source `{src_name}`: uncommitted changes")
            if _s_note and _s_note != "not a git repo":
                issues.append(f"skill_source `{src_name}`: {_s_note}")
            if s_behind > 0:
                issues.append(f"skill_source `{src_name}`: {s_behind} incoming commit(s)")
        skills = discover_skills(src)
        for target_dir in src["targets"]:
            for skill_name, skill_dir in skills:
                dst = target_dir / skill_name
                if not os.path.lexists(dst):
                    issues.append(f"skill_source `{src_name}`: missing link {dst}")
                elif not _is_link_or_junction(dst) or dst.resolve() != skill_dir.resolve():
                    issues.append(f"skill_source `{src_name}`: drifted link {dst}")
        if src.get("hermes_external_dir") and hermes_ext_norm is not None:
            if _norm_dir(src_path) not in hermes_ext_norm:
                issues.append(f"hermes: missing external_dir for skill_source `{src_name}`")
        if verbose:
            infos.append(f"skill_source `{src_name}`: {len(skills)} skill(s) checked")

    if (manifest.get("parity_file") and not pending_install) or live_skills:
        from . import parity
        try:
            cfg = parity.policy(manifest)
            issues.extend(parity.issues(home, paths, cfg, skill_sources))
            if live_skills:
                if explicit_home is not None or plat != detect_platform():
                    raise ValueError("Live discovery requires the native user and platform")
                issues.extend(parity.check_live(cfg, skill_sources, home))
        except (ValueError, TypeError, KeyError, OSError, yaml.YAMLError) as exc:
            issues.append(f"Parity check failed ({type(exc).__name__})")

    # 6. Optional live stdio smoke test
    if smoke and py.exists():
        for mcp_name, spec in mcps.items():
            if spec["transport"] != "stdio":
                continue
            try:
                ok, detail = asyncio.run(asyncio.wait_for(_smoke_test_stdio(spec["command"], spec["args"]), timeout=10))
                if verbose and ok:
                    infos.append(f"smoke {mcp_name}: ok ({detail})")
            except Exception:
                issues.append(f"smoke {mcp_name} failed")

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
