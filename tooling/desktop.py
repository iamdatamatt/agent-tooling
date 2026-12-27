"""Portable host inventory and explicit opt-in user defaults."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tomllib

import yaml
import tomlkit

from .manifest import detect_platform, load_manifest
from .preferences import preferences, render
from .sync import harness_paths, replace_file

MAPPING = yaml.safe_load(Path(__file__).with_suffix(".yaml").read_text(encoding="utf-8"))


def settings_files(home, platform):
    paths = harness_paths(home, platform)
    base = home or Path.home()
    claude = base / ".claude"
    if home is None and os.environ.get("CLAUDE_CONFIG_DIR"):
        claude = Path(os.environ["CLAUDE_CONFIG_DIR"])
    files = {
        "codex": paths["codex"],
        "claude": claude / "settings.json",
        "agy": base / ".gemini/antigravity-cli/settings.json",
        "hermes": paths["hermes"],
    }
    for profile in sorted((paths["hermes"].parent / "profiles").glob("*/config.yaml")):
        if profile.resolve().is_relative_to(paths["hermes"].parent.resolve()):
            files[f"hermes/{profile.parent.name}"] = profile
    return files


def get_value(data, key):
    for part in key.split("."):
        if not isinstance(data, dict):
            raise ValueError("Invalid settings section")
        data = data.get(part, {})
    return data if isinstance(data, (str, int, float, bool)) else None


def read_settings(path):
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    parse = {".toml": tomllib.loads, ".yaml": yaml.safe_load, ".json": json.loads}[path.suffix]
    data = parse(text)
    if not isinstance(data, dict):
        raise ValueError("Expected settings object")
    return raw, data


def inventory(home, platform, disabled=()):
    from .doctor import _read_harness_servers

    result = {"platform": platform, "settings": {}, "mcp_names": {}, "guidance": MAPPING["guidance"]}
    for name, path in settings_files(home, platform).items():
        if name.split("/")[0] in disabled or not path.is_file():
            continue
        spec = MAPPING["hosts"][name.split("/")[0]]
        _, data = read_settings(path)
        result["settings"][name] = {k: get_value(data, k) for k in [*spec["access"], *spec["review"]]}
    for name, path in harness_paths(home, platform).items():
        if name not in disabled and path.is_file():
            result["mcp_names"][name] = sorted(_read_harness_servers(name, path)[0])
    for name, path in settings_files(home, platform).items():
        if "hermes" not in disabled and name.startswith("hermes/") and path.is_file():
            result["mcp_names"][name] = sorted(_read_harness_servers("hermes", path)[0])
    if platform == "mac":
        config = (home or Path.home()) / "Library/Application Support/Claude/claude_desktop_config.json"
        if config.is_file():
            result["mcp_names"]["claude_desktop"] = sorted(_read_harness_servers("claude", config)[0])
    desktop = (home or Path.home()) / ".gemini/config/config.json"
    if "agy" not in disabled and desktop.is_file():
        result["antigravity_desktop_preset"] = get_value(read_settings(desktop)[1], "userSettings.permissionPreset")
    return result


def changes(home, platform, disabled=()):
    for name, path in settings_files(home, platform).items():
        if name.split("/")[0] in disabled:
            continue
        if not path.is_file():
            continue
        target = MAPPING["hosts"][name.split("/")[0]]["access"]
        raw, current = read_settings(path)
        diff = {k: v for k, v in target.items() if get_value(current, k) != v}
        if diff:
            yield name, path, raw, diff


def write_defaults(path, raw, diff):
    if path.is_symlink() or path.read_bytes() != raw:
        raise ValueError("Changed or linked settings file")
    text = raw.decode("utf-8-sig")
    is_toml = path.suffix == ".toml"
    data = tomlkit.parse(text) if is_toml else json.loads(text)
    for key, value in diff.items():
        parent = data
        parts = key.split(".")
        for part in parts[:-1]:
            parent = parent.setdefault(part, {})
        parent[parts[-1]] = value
    output = tomlkit.dumps(data) if is_toml else json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    replace_file(path, raw, output, newline="")


def live_script(name, repo):
    script = Path(__file__).with_name(name)
    if detect_platform() == "wsl":
        # Windows RemoteSigned may reject a script on a WSL network share.
        manifest = repo / "manifest.local.yaml"
        local_config = (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}) if manifest.exists() else {}
        windows = os.environ.get("AGENT_TOOLING_WINDOWS_ROOT") or local_config.get("windows_checkout")
        if windows:
            local = Path(windows) / "tooling" / name
            if local.read_text(encoding="utf-8") != script.read_text(encoding="utf-8"):
                raise ValueError("Windows checker differs from WSL")
            script = local
        return subprocess.check_output(["wslpath", "-w", str(script)], text=True).strip()
    if detect_platform() != "win":
        raise ValueError("Live checks require Windows or WSL")
    return str(script)


def run_live(repo, name, payload, capture=False):
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", live_script(name, repo)],
        input=json.dumps(payload).encode(), timeout=180, capture_output=capture, check=capture,
    )


def live_check(repo, prefs):
    if not prefs:
        raise ValueError("Missing preferences")
    payload = {"shared": render(prefs, "shared"), "spoken": render(prefs, "skydive"),
               "branch_prefix": prefs.get("branch_prefix"), "pull_request": prefs.get("pull_request")}
    return run_live(repo, "check-desktop.ps1", payload).returncode


def live_inventory(repo, prefs):
    payload = {"switches": MAPPING["switches"], "choices": MAPPING["choices"],
               "branch_prefix": prefs.get("branch_prefix"),
               "guidance": render(prefs, "claude-desktop") if prefs else None}
    return json.loads(run_live(repo, "inventory.ps1", payload, capture=True).stdout)


def compare(previous, current):
    """Compare only settings and inventory metadata. Never copy free-form prompts into a diff."""
    result = {"previous_platform": previous.get("platform"), "settings": {}, "mcp_names": {}}
    for name in previous["settings"].keys() | current["settings"].keys():
        if name not in current["settings"] or name not in previous["settings"]:
            result["settings"][name] = "only in previous" if name in previous["settings"] else "only in current"
            continue
        left, right = previous["settings"][name], current["settings"][name]
        changed = {k: [left.get(k), right.get(k)] for k in sorted(left.keys() | right.keys())
                   if k in current["settings"][name] and left.get(k) != right.get(k)}
        if changed:
            result["settings"][name] = changed
    for name in previous["mcp_names"].keys() | current["mcp_names"].keys():
        left, right = set(previous["mcp_names"].get(name, [])), set(current["mcp_names"].get(name, []))
        if left != right:
            result["mcp_names"][name] = {"previous_only": sorted(left - right), "current_only": sorted(right - left)}
    result["same_preferences"] = previous.get("preferences") == current.get("preferences")
    # Only compare observations, never include raw prompt or panel text.
    def observed(label, before, after, key):
        if key not in before and key not in after:
            return
        if key not in before or key not in after:
            status = "only in previous" if key in before else "only in current"
            result.setdefault("availability", {})[label] = status
        elif before[key] != after[key]:
            result.setdefault("changed", []).append(label)

    observed("antigravity_desktop_preset", previous, current, "antigravity_desktop_preset")
    old_apps, new_apps = previous.get("desktop", {}), current.get("desktop", {})
    for app in sorted(old_apps.keys() | new_apps.keys()):
        if app not in old_apps or app not in new_apps:
            observed(app, old_apps, new_apps, app)
            continue
        left, right = old_apps[app], new_apps[app]
        for field in ("status", "guidance_matches"):
            observed(f"{app}.{field}", left, right, field)
        a = left.get("panels", {})
        b = right.get("panels", {})
        changed = {}
        for panel in a.keys() | b.keys():
            if a.get(panel) is None or b.get(panel) is None:
                if a.get(panel) != b.get(panel):
                    result.setdefault("availability", {})[f"{app}.{panel}"] = (
                        "only in previous" if a.get(panel) is not None else "only in current")
                continue
            old, new = a[panel], b[panel]
            keys = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
            if keys:
                changed[panel] = keys
        if changed:
            result.setdefault("desktop", {})[app] = changed
    return result


def run_desktop(args):
    platform = args.platform or detect_platform()
    base = args.home or Path.home()
    disabled = []
    if args.action != "backup" and (args.repo_root / "manifest.yaml").exists():
        disabled = load_manifest(args.repo_root).get("disabled_clients", [])
    report = inventory(args.home, platform, disabled)
    if args.action == "backup":
        report["observed_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        report["mirror"] = MAPPING["mirror"]
        report["access_targets"] = {k: spec["access"] for k, spec in MAPPING["hosts"].items()}
        report["preferences"] = preferences(args.repo_root)
        if args.live:
            report["desktop"] = live_inventory(args.repo_root, report["preferences"])
            report["choices"] = MAPPING["choices"]
            for app, entry in report["desktop"].items():
                print(app, entry["status"])
        if args.schemas:
            from .schema_inventory import catalog
            report["catalog"] = catalog(MAPPING["hosts"], settings_files(args.home, platform))
        if args.compare:
            previous = yaml.safe_load(args.compare.read_text(encoding="utf-8"))
            if not isinstance(previous, dict) or not all(isinstance(previous.get(k), dict) for k in ("settings", "mcp_names")):
                raise ValueError("Expected desktop backup")
            report["comparison"] = compare(previous, report)
        folder = base / ".config/agent-tooling/backups"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=f"desktop-{stamp}-",
                                         suffix=".yaml", dir=folder, delete=False) as f:
            yaml.safe_dump(report, f, allow_unicode=True, sort_keys=False)
        print("Private inventory saved", f.name)
        return 0
    for name, servers in report["mcp_names"].items():
        print(f"{name}: {len(servers)} configured MCPs")
    failed = False
    if not report["settings"]:
        print("No supported user settings files found.")
        failed = True
    if args.full_access:
        pending = list(changes(args.home, platform, disabled))
        for name, path, raw, diff in pending:
            if name.startswith("hermes"):
                print(name, "use Hermes config set approvals.mode off for this profile")
                failed = True
            elif args.apply:
                write_defaults(path, raw, diff)
                print(name, "updated", ", ".join(diff))
            else:
                print(name, "differs", ", ".join(diff))
                failed = args.action == "doctor" or failed
        if not pending and report["settings"]:
            print("No differences in detected CLI access defaults.")
        if report.get("antigravity_desktop_preset") not in (None, "AGENT_PERMISSION_PRESET_TURBO"):
            print("Antigravity Desktop: check Permissions > This computer > Turbo")
            failed = True
    if args.apply and any(changes(args.home, platform, disabled)):
        failed = True
    if getattr(args, "live_skills", False):
        from .manifest import resolve_skill_sources
        from .parity import expected
        names = sorted(expected(resolve_skill_sources(load_manifest(args.repo_root))))
        if not names:
            raise ValueError("No managed skills to compare")
        clients = ["chatgpt"] if "agy" in disabled else ["chatgpt", "agy"]
        payload = {"skills": names, "clients": clients}
        failed = run_live(args.repo_root, "check-skills.ps1", payload).returncode != 0 or failed
    if args.live:
        failed = live_check(args.repo_root, preferences(args.repo_root)) != 0 or failed
    return int(failed)
