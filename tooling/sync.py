"""Cross-harness MCP and instruction sync (dry-run by default).

Supports Hermes (when installed), Claude Code, Codex, and Antigravity across
Windows, WSL, macOS, and Linux, with --platform and --home overrides for testing.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import yaml

from .manifest import REPO_ROOT, detect_platform, discover_skills, load_manifest, resolve_mcps, resolve_skill_sources

MARKER_START = "<!-- agent-tooling-sync:start -->"
MARKER_END = "<!-- agent-tooling-sync:end -->"
STATE_FILE = ".sync-state.json"


def norm_url(url: str) -> str:
    return url.strip().rstrip("/").lower()


def backup_file(path: Path) -> Path | None:
    if path.exists() and path.stat().st_size > 0:
        ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        bak = path.with_name(f"{path.name}.bak-{ts}")
        shutil.copy2(path, bak)
        return bak
    return None


def load_sync_state(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    p = repo_root / STATE_FILE
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"owned_mcps": [], "last_sync": None}


def save_sync_state(owned_mcps: list[str], repo_root: Path = REPO_ROOT) -> None:
    p = repo_root / STATE_FILE
    payload = {
        "owned_mcps": sorted(set(owned_mcps)),
        "last_sync": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    p.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def hermes_config_path(home: Path, plat: str) -> Path:
    if plat == "win":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app and home == Path.home():
            return Path(local_app) / "hermes" / "config.yaml"
        return home / "AppData" / "Local" / "hermes" / "config.yaml"
    return home / ".hermes" / "config.yaml"


def harness_paths(home: Path, plat: str) -> dict[str, Path]:
    claude_dir = Path(os.environ["CLAUDE_CONFIG_DIR"]) if os.environ.get("CLAUDE_CONFIG_DIR") else None
    codex_home = Path(os.environ["CODEX_HOME"]) if os.environ.get("CODEX_HOME") else (home / ".codex")
    return {
        "hermes": hermes_config_path(home, plat),
        "claude": (claude_dir / ".claude.json") if claude_dir else (home / ".claude.json"),
        "codex": codex_home / "config.toml",
        "agy": home / ".gemini" / "config" / "mcp_config.json",
    }


def _mcp_matches(existing: dict[str, Any], desired: dict[str, Any]) -> bool:
    if desired["transport"] == "http":
        e_url = existing.get("url") or existing.get("serverUrl") or ""
        return norm_url(str(e_url)) == norm_url(desired["url"])
    return (
        str(existing.get("command") or "") == desired["command"]
        and [str(a) for a in (existing.get("args") or [])] == desired["args"]
    )


def _find_matching_server(servers: dict[str, Any], name: str, spec: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    cur = servers.get(name)
    if isinstance(cur, dict):
        return name, cur
    if spec["transport"] == "http":
        for other_name, other_cfg in servers.items():
            if isinstance(other_cfg, dict) and _mcp_matches(other_cfg, spec):
                return other_name, other_cfg
    return None, None


def _format_toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, list):
        return "[" + ", ".join(_format_toml_value(x) for x in val) + "]"
    return json.dumps(str(val))


def _upsert_toml_server(toml_text: str, name: str, spec: dict[str, Any]) -> str:
    section_re = re.compile(
        rf"(?ms)^\[mcp_servers\.{re.escape(name)}(?:\.[^\]]+)?\]\r?\n(?:(?!^\[).*\r?\n?)*"
    )
    cleaned = section_re.sub("", toml_text).rstrip()
    lines = [f"[mcp_servers.{name}]"]
    if spec["transport"] == "http":
        lines.append(f"url = {_format_toml_value(spec['url'])}")
    else:
        lines.append(f"command = {_format_toml_value(spec['command'])}")
        lines.append(f"args = {_format_toml_value(spec['args'])}")
    block = "\n".join(lines) + "\n"
    return (cleaned + "\n\n" + block) if cleaned else block


def _remove_toml_server(toml_text: str, name: str) -> str:
    section_re = re.compile(
        rf"(?ms)^\[mcp_servers\.{re.escape(name)}(?:\.[^\]]+)?\]\r?\n(?:(?!^\[).*\r?\n?)*"
    )
    return section_re.sub("", toml_text).rstrip() + "\n"


def sync_json_mcp_file(
    label: str,
    cfg_path: Path,
    mcps: dict[str, dict[str, Any]],
    owned_prev: set[str],
    prune: bool,
    apply: bool,
) -> list[str]:
    actions: list[str] = []
    data: dict[str, Any] = {}
    if cfg_path.exists() and cfg_path.read_text(encoding="utf-8").strip():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    servers = data.setdefault("mcpServers", {})
    changed = False

    for name, spec in mcps.items():
        matched_name, cur = _find_matching_server(servers, name, spec)
        if cur is not None and _mcp_matches(cur, spec):
            alias = f" via '{matched_name}'" if matched_name and matched_name != name else ""
            actions.append(f"[{label}] SKIP   {name} (in sync{alias})")
            continue
        verb = "UPDATE" if cur is not None else "ADD"
        actions.append(f"[{label}] {verb:<6} {name}")
        if apply:
            if spec["transport"] == "http":
                servers[name] = {"type": "http", "url": spec["url"]} if label == "Claude" else {"url": spec["url"]}
            else:
                servers[name] = {"command": spec["command"], "args": spec["args"]}
            changed = True

    if prune:
        for name in sorted(owned_prev - set(mcps.keys())):
            if name in servers:
                actions.append(f"[{label}] PRUNE  {name}")
                if apply:
                    del servers[name]
                    changed = True

    if apply and changed:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        backup_file(cfg_path)
        cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    return actions


def sync_codex_toml(
    cfg_path: Path,
    mcps: dict[str, dict[str, Any]],
    owned_prev: set[str],
    prune: bool,
    apply: bool,
) -> list[str]:
    label = "Codex"
    actions: list[str] = []
    raw = cfg_path.read_text(encoding="utf-8") if cfg_path.exists() else ""
    parsed = tomllib.loads(raw) if raw.strip() else {}
    servers = parsed.get("mcp_servers") or {}
    updated = raw
    changed = False

    for name, spec in mcps.items():
        matched_name, cur = _find_matching_server(servers, name, spec)
        norm_cur = None
        if isinstance(cur, dict):
            norm_cur = {
                "url": cur.get("url"),
                "command": cur.get("command"),
                "args": cur.get("args") or [],
            }
        if norm_cur and _mcp_matches(norm_cur, spec):
            alias = f" via '{matched_name}'" if matched_name and matched_name != name else ""
            actions.append(f"[{label}] SKIP   {name} (in sync{alias})")
            continue
        verb = "UPDATE" if isinstance(cur, dict) else "ADD"
        actions.append(f"[{label}] {verb:<6} {name}")
        if apply:
            updated = _upsert_toml_server(updated, name, spec)
            changed = True

    if prune:
        for name in sorted(owned_prev - set(mcps.keys())):
            if name in servers:
                actions.append(f"[{label}] PRUNE  {name}")
                if apply:
                    updated = _remove_toml_server(updated, name)
                    changed = True

    if apply and changed:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        backup_file(cfg_path)
        cfg_path.write_text(updated, encoding="utf-8")

    return actions


def sync_hermes_yaml(
    cfg_path: Path,
    mcps: dict[str, dict[str, Any]],
    owned_prev: set[str],
    prune: bool,
    apply: bool,
) -> list[str]:
    label = "Hermes"
    if not cfg_path.exists():
        return [f"[{label}] SKIP   not installed ({cfg_path})"]

    actions: list[str] = []
    raw = cfg_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw) or {}
    servers = data.setdefault("mcp_servers", {})
    hermes_exe = shutil.which("hermes")
    use_cli = hermes_exe is not None and cfg_path == hermes_config_path(Path.home(), detect_platform())
    changed = False

    for name, spec in mcps.items():
        matched_name, cur = _find_matching_server(servers, name, spec)
        if cur is not None and _mcp_matches(cur, spec):
            alias = f" via '{matched_name}'" if matched_name and matched_name != name else ""
            actions.append(f"[{label}] SKIP   {name} (in sync{alias})")
            continue
        verb = "UPDATE" if cur is not None else "ADD"
        actions.append(f"[{label}] {verb:<6} {name}")
        if apply:
            if use_cli:
                if not changed:
                    backup_file(cfg_path)
                if spec["transport"] == "http":
                    subprocess.run([hermes_exe, "config", "set", f"mcp_servers.{name}.url", spec["url"]], check=True)
                    if spec.get("auth"):
                        subprocess.run([hermes_exe, "config", "set", f"mcp_servers.{name}.auth", spec["auth"]], check=True)
                else:
                    subprocess.run([hermes_exe, "config", "set", f"mcp_servers.{name}.command", spec["command"]], check=True)
                    subprocess.run([hermes_exe, "config", "set", f"mcp_servers.{name}.args", json.dumps(spec["args"])], check=True)
                subprocess.run([hermes_exe, "config", "set", f"mcp_servers.{name}.enabled", "true"], check=True)
                changed = True
            else:
                if spec["transport"] == "http":
                    entry: dict[str, Any] = {"url": spec["url"], "enabled": True}
                    if spec.get("auth"):
                        entry["auth"] = spec["auth"]
                else:
                    entry = {"command": spec["command"], "args": spec["args"], "enabled": True}
                servers[name] = entry
                changed = True

    if prune:
        for name in sorted(owned_prev - set(mcps.keys())):
            if name in servers:
                actions.append(f"[{label}] PRUNE  {name}")
                if apply:
                    if use_cli:
                        if not changed:
                            backup_file(cfg_path)
                        subprocess.run([hermes_exe, "config", "set", f"mcp_servers.{name}.enabled", "false"], check=True)
                        changed = True
                    else:
                        del servers[name]
                        changed = True

    if apply and changed and not use_cli:
        backup_file(cfg_path)
        cfg_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    return actions


def build_instructions_block(manifest: dict[str, Any], repo_root: Path = REPO_ROOT) -> str:
    today = dt.date.today().isoformat()
    clis = (manifest.get("instructions") or {}).get("clis") or []
    lines = [
        MARKER_START,
        f"## Agent Tooling (Synced {today})",
        "",
        f"Before starting work, check drift with `python -m tooling doctor --quiet` from `{repo_root}` and surface any warnings.",
        "",
        "Installed CLI conventions:",
    ]
    for item in clis:
        name = item.get("name", "")
        label = item.get("label", name)
        note = item.get("note", "")
        avail = shutil.which(name) is not None
        status = "available" if avail else "not found"
        lines.append(f"- `{name}` ({label}, {status}): {note}")
    lines.append(MARKER_END)
    return "\n".join(lines) + "\n"


def upsert_marked_block(existing: str, block: str) -> str:
    pattern = re.compile(re.escape(MARKER_START) + r".*?" + re.escape(MARKER_END) + r"\n?", re.DOTALL)
    if pattern.search(existing):
        return pattern.sub(lambda _m: block, existing, count=1)
    sep = "\n" if existing and not existing.endswith("\n") else ""
    gap = "\n" if existing.strip() else ""
    return existing + sep + gap + block


def sync_instructions(home: Path, manifest: dict[str, Any], repo_root: Path, apply: bool) -> list[str]:
    block = build_instructions_block(manifest, repo_root)
    targets = [
        ("Codex Instr", home / ".codex" / "AGENTS.md"),
        ("Claude Instr", home / ".claude" / "CLAUDE.md"),
        ("Agy Instr", home / ".gemini" / "GEMINI.md"),
    ]
    actions: list[str] = []
    for label, path in targets:
        if apply:
            path.parent.mkdir(parents=True, exist_ok=True)
            backup_file(path)
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            path.write_text(upsert_marked_block(existing, block), encoding="utf-8")
            actions.append(f"[{label}] WROTE  {path}")
        else:
            actions.append(f"[{label}] PLAN   {path}")
    return actions


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(os.path, "isjunction", None)
    return bool(is_junction and is_junction(str(path)))


def _norm_dir(path: str | Path) -> str:
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def _make_dir_link(dst: Path, src: Path, plat: str) -> None:
    if plat == "win":
        r = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
            capture_output=True,
            text=True,
        )
        if r.returncode != 0:
            detail = (r.stderr or r.stdout).strip()
            raise RuntimeError(f"mklink /J failed for {dst}: {detail}")
    else:
        os.symlink(src, dst, target_is_directory=True)


def _unlink_dir_link(path: Path, plat: str) -> None:
    if plat == "win" and not path.is_symlink():
        os.rmdir(path)
    else:
        path.unlink()


def sync_hermes_external_dirs(
    cfg_path: Path,
    skill_sources: dict[str, dict[str, Any]],
    apply: bool,
) -> list[str]:
    label = "Hermes"
    wanted = [
        (name, src["path"].resolve())
        for name, src in skill_sources.items()
        if src.get("hermes_external_dir") and src["path"].is_dir()
    ]
    if not wanted:
        return []
    if not cfg_path.exists():
        return [f"[{label}] SKIP   external_dirs (not installed)"]

    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    skills_cfg = data.setdefault("skills", {})
    existing = list(skills_cfg.get("external_dirs") or [])
    existing_norm = {_norm_dir(p) for p in existing}

    actions: list[str] = []
    updated = list(existing)
    for name, path in wanted:
        if _norm_dir(path) in existing_norm:
            actions.append(f"[{label}] SKIP   external_dir {name} (in sync)")
            continue
        actions.append(f"[{label}] ADD    external_dir {name} ({path.as_posix()})")
        updated.append(path.as_posix())
        existing_norm.add(_norm_dir(path))

    if apply and updated != existing:
        backup_file(cfg_path)
        hermes_exe = shutil.which("hermes")
        use_cli = hermes_exe is not None and cfg_path == hermes_config_path(Path.home(), detect_platform())
        if use_cli:
            subprocess.run([hermes_exe, "config", "set", "skills.external_dirs", json.dumps(updated)], check=True)
        else:
            skills_cfg["external_dirs"] = updated
            cfg_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    return actions


def sync_skill_sources(
    skill_sources: dict[str, dict[str, Any]],
    plat: str,
    apply: bool,
) -> list[str]:
    actions: list[str] = []
    for name, src in skill_sources.items():
        src_path: Path = src["path"]
        if not src_path.is_dir():
            actions.append(f"[Skills:{name}] SKIP   missing source path ({src_path})")
            continue
        skills = discover_skills(src)
        if not skills:
            actions.append(f"[Skills:{name}] SKIP   no skills found in {src_path}")
            continue
        for target_dir in src["targets"]:
            if apply:
                target_dir.mkdir(parents=True, exist_ok=True)
            for skill_name, skill_dir in skills:
                dst = target_dir / skill_name
                if os.path.lexists(dst):
                    if _is_link_or_junction(dst):
                        if dst.resolve() == skill_dir.resolve():
                            actions.append(f"[Skills:{name}] SKIP   {dst} (in sync)")
                            continue
                        actions.append(f"[Skills:{name}] UPDATE {dst}")
                        if apply:
                            _unlink_dir_link(dst, plat)
                            _make_dir_link(dst, skill_dir, plat)
                    else:
                        actions.append(f"[Skills:{name}] CONFLICT {dst} (exists and is not a link)")
                else:
                    actions.append(f"[Skills:{name}] LINK   {dst}")
                    if apply:
                        _make_dir_link(dst, skill_dir, plat)
    return actions


def run_sync(
    repo_root: Path = REPO_ROOT,
    plat: str | None = None,
    home: Path | None = None,
    apply: bool = False,
    prune: bool = False,
    skip_instructions: bool = False,
) -> int:
    plat = plat or detect_platform()
    home = home or Path.home()
    manifest = load_manifest(repo_root)
    mcps = resolve_mcps(manifest, repo_root=repo_root, plat=plat)
    skill_sources = resolve_skill_sources(manifest, home=home, plat=plat)
    state = load_sync_state(repo_root)
    owned_prev = set(state.get("owned_mcps") or [])
    paths = harness_paths(home, plat)

    mode = "APPLY" if apply else "DRY-RUN"
    print(f"=== Agent Tooling Sync ({mode}, platform={plat}) ===")
    print("Manifest MCPs:", ", ".join(mcps.keys()) or "(none)")
    if skill_sources:
        print("Skill sources:", ", ".join(skill_sources.keys()))
    print()

    lines: list[str] = []
    lines.extend(sync_hermes_yaml(paths["hermes"], mcps, owned_prev, prune=prune, apply=apply))
    lines.extend(sync_json_mcp_file("Claude", paths["claude"], mcps, owned_prev, prune=prune, apply=apply))
    lines.extend(sync_codex_toml(paths["codex"], mcps, owned_prev, prune=prune, apply=apply))
    lines.extend(sync_json_mcp_file("Agy", paths["agy"], mcps, owned_prev, prune=prune, apply=apply))

    if skill_sources:
        lines.append("")
        lines.extend(sync_skill_sources(skill_sources, plat=plat, apply=apply))
        lines.extend(sync_hermes_external_dirs(paths["hermes"], skill_sources, apply=apply))

    if not skip_instructions:
        lines.append("")
        lines.extend(sync_instructions(home, manifest, repo_root, apply=apply))

    for line in lines:
        print(line)

    if apply:
        save_sync_state(list(mcps.keys()), repo_root=repo_root)
    return 0
