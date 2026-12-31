"""Cross-harness MCP and instruction sync (dry-run by default).

Supports Hermes (when installed), Claude Code, Codex, and Antigravity across
Windows, WSL, macOS, and Linux, with --platform and --home overrides for testing.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from filelock import FileLock
import yaml

from .manifest import (REPO_ROOT, detect_platform, discover_skills, load_manifest, parse_yaml,
                       project_python_command, resolve_mcps, resolve_skill_sources)

from .preferences import preferences, render, snapshot

MARKER_START = "<!-- agent-tooling-sync:start -->"
MARKER_END = "<!-- agent-tooling-sync:end -->"
STATE_FILE = ".sync-state.json"
KEEP_BACKUPS = 5


class ConnectionConflict(ValueError):
    """A connection change needs manual review before sync can continue."""


def norm_url(url: str) -> str:
    parts = urlsplit(url.strip())
    userinfo, sep, host = parts.netloc.rpartition("@")
    return urlunsplit((parts.scheme, userinfo + sep + host.lower(), parts.path, parts.query, parts.fragment))


def backup_file(path: Path) -> Path | None:
    if not path.exists() or not path.stat().st_size:
        return None
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f"{path.name}.bak-{ts}-", delete=False) as tmp:
        bak = Path(tmp.name)
    shutil.copy2(path, bak)
    # Keep recognizing legacy timestamps without the six microsecond digits.
    pattern = re.compile(re.escape(path.name) + r"\.bak-\d{8}-\d{6}(?:-\d{6})?(?:-[a-z0-9_]{8})?")
    older = sorted(p for p in path.parent.iterdir() if pattern.fullmatch(p.name) and p != bak)
    for old in older[:-(KEEP_BACKUPS - 1)]:
        old.unlink(missing_ok=True)
    return bak


def read_file(path: Path) -> tuple[bytes | None, str]:
    """Return a file's exact bytes, for replace_file, and its text."""
    if not path.exists():
        return None, ""
    raw = path.read_bytes()
    return raw, raw.decode("utf-8").replace("\r\n", "\n")


def replace_file(path: Path, original: bytes | None, text: str, newline: str | None = None) -> None:
    """Back up and replace a file in one step, unless another program changed it since it was read."""
    target = path.resolve()  # Keep a linked settings file linked.
    target.parent.mkdir(parents=True, exist_ok=True)
    if original is None:
        with target.open("x", encoding="utf-8", newline=newline) as stream:
            stream.write(text)
        return
    backup_file(path)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline=newline, dir=target.parent, delete=False) as tmp:
        tmp.write(text)
    try:
        shutil.copymode(target, tmp.name)
        if target.read_bytes() != original:
            raise ValueError(f"{path} changed while it was being updated. Run the command again.")
        os.replace(tmp.name, target)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def load_sync_state(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    p = repo_root / STATE_FILE
    if p.exists():
        try:
            state = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(state, dict):
                return state
        except json.JSONDecodeError:
            pass
    return {}


def _fingerprint(value: Any) -> str:
    # Keep config paths, URLs, environment settings and arguments out of sync state.
    encoded = json.dumps(value, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def save_sync_state(state: dict[str, Any], repo_root: Path) -> None:
    p = repo_root / STATE_FILE
    tmp = tempfile.NamedTemporaryFile("w", dir=p.parent, encoding="utf-8", delete=False)
    try:
        with tmp:
            json.dump(state, tmp, indent=2)
            tmp.write("\n")
        os.replace(tmp.name, p)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def hermes_config_path(home: Path, plat: str, *, use_env: bool = True) -> Path:
    if plat == "win":
        local_app = os.environ.get("LOCALAPPDATA")
        if use_env and local_app and home == Path.home():
            return Path(local_app) / "hermes" / "config.yaml"
        return home / "AppData" / "Local" / "hermes" / "config.yaml"
    return home / ".hermes" / "config.yaml"


def harness_paths(home: Path | None, plat: str) -> dict[str, Path]:
    use_env = home is None
    home = home or Path.home()
    claude_dir = os.environ.get("CLAUDE_CONFIG_DIR") if use_env else None
    codex_home = os.environ.get("CODEX_HOME") if use_env else None
    return {
        "hermes": hermes_config_path(home, plat, use_env=use_env),
        "claude": (Path(claude_dir) / ".claude.json") if claude_dir else (home / ".claude.json"),
        "codex": (Path(codex_home) if codex_home else home / ".codex") / "config.toml",
        "agy": home / ".gemini" / "config" / "mcp_config.json",
    }


def _mcp_matches(existing: dict[str, Any], desired: dict[str, Any], *, hermes: bool = False) -> bool:
    if hermes and (not existing.get("enabled", True) or existing.get("auth") != desired.get("auth")):
        return False
    if desired["transport"] == "http":
        e_url = existing.get("url") or existing.get("serverUrl") or ""
        return (
            "command" not in existing
            and "args" not in existing
            and norm_url(str(e_url)) == norm_url(desired["url"])
        )
    return (
        "url" not in existing and "serverUrl" not in existing
        and str(existing.get("command") or "") == desired["command"]
        and [str(a) for a in (existing.get("args") or [])] == desired["args"]
    )


def _find_matching_server(
    servers: dict[str, Any], name: str, spec: dict[str, Any], *, hermes: bool = False,
) -> tuple[str | None, dict[str, Any] | None]:
    cur = servers.get(name)
    if isinstance(cur, dict):
        return name, cur
    if spec["transport"] == "http":
        for other_name, other_cfg in servers.items():
            if isinstance(other_cfg, dict) and _mcp_matches(other_cfg, spec) and (
                not hermes or other_cfg.get("auth") == spec.get("auth")
            ):
                return other_name, other_cfg
    return None, None


def _server_entry(label: str, spec: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    # Replace transport fields, retaining user-managed options such as timeouts.
    entry = current.copy()
    for key in ("command", "args", "url", "serverUrl", "type"):
        entry.pop(key, None)
    if spec["transport"] == "http":
        entry["url"] = spec["url"]
        if label == "Claude":
            entry["type"] = "http"
    else:
        entry.update(command=spec["command"], args=spec["args"])
    if label == "Hermes":
        entry["enabled"] = True
        entry.pop("auth", None)
        if spec.get("auth"):
            entry["auth"] = spec["auth"]
    return entry


def _edit_toml(raw: str, changes: dict[str, dict[str, Any] | None]) -> str:
    import tomlkit
    from tomlkit.items import InlineTable

    doc = tomlkit.parse(raw)
    if "mcp_servers" not in doc:
        doc["mcp_servers"] = tomlkit.table()
    servers = doc["mcp_servers"]
    for name, entry in changes.items():
        if entry is None:
            del servers[name]
            continue
        if name not in servers:
            servers[name] = tomlkit.inline_table() if isinstance(servers, InlineTable) else tomlkit.table()
        table = servers[name]
        for key in set(table) - entry.keys():
            del table[key]
        for key, value in entry.items():
            if key not in table or table[key] != value:
                table[key] = value
    result = tomlkit.dumps(doc)
    tomllib.loads(result)
    return result


def _apply_hermes_cli(
    path: Path, before: dict[str, Any], changes: dict[str, dict[str, Any] | None],
    profile: str, completed: Callable[[str], None],
) -> bool:
    exe = shutil.which("hermes")
    native = hermes_config_path(Path.home(), detect_platform())
    if profile:
        native = native.parent / "profiles" / profile / "config.yaml"
    if not exe or path != native:
        return False
    # A dotted CLI key cannot represent literal dots or remove obsolete fields.
    # Use the YAML writer for the whole batch when switching transports.
    for name, entry in changes.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or (
            entry is not None and before.get(name, {}).keys() - entry.keys()
        ):
            return False
    backup_file(path)
    for name, entry in changes.items():
        fields = {"enabled": False} if entry is None else entry
        for key, value in fields.items():
            if before.get(name, {}).get(key) == value:
                continue
            arg = value if isinstance(value, str) else json.dumps(value)
            flags = ["-p", profile] if profile else []
            subprocess.run([exe, *flags, "config", "set", f"mcp_servers.{name}.{key}", arg], check=True)
        completed(name)
    return True


# Only known non-sensitive options may follow a changed connection. A new
# client option (including a dynamic header helper) requires manual review.
_SAFE_CONNECTION_FIELDS = {
    "type", "url", "serverUrl", "command", "args", "enabled", "disabled",
    "timeout", "timeout_ms", "startup_timeout_sec", "startup_timeout_ms", "tool_timeout_sec",
}


def sync_mcp_file(
    label: str,
    cfg_path: Path,
    mcps: dict[str, dict[str, Any]],
    state: dict[str, Any],
    prune: bool,
    apply: bool,
    profile: str = "",
) -> list[str]:
    hermes = label == "Hermes"
    if hermes and not cfg_path.exists():
        return [f"[{label}] SKIP   not installed ({cfg_path})"]
    original, raw = read_file(cfg_path)
    if hermes:
        data = parse_yaml(raw, "Hermes configuration") or {}
    elif label == "Codex":
        data = tomllib.loads(raw)
    else:
        data = json.loads(raw) if raw.strip() else {}
    key = "mcp_servers" if label in ("Codex", "Hermes") else "mcpServers"
    servers = data.setdefault(key, {})
    before = servers.copy()
    actions: list[str] = []
    changes: dict[str, dict[str, Any] | None] = {}
    # Name-only legacy state cannot establish ownership of any particular entry.
    config_id = _fingerprint(_norm_dir(cfg_path))
    managed = state.setdefault("managed", {})
    owned = dict(managed.get(config_id, {}))
    for name in sorted(owned):
        if name not in servers or owned[name] != _fingerprint(servers[name]):
            del owned[name]
            if prune and name in servers and name not in mcps:
                actions.append(f"[{label}] KEEP   {name} (locally modified)")
        elif prune and name not in mcps:
            if hermes and servers[name].get("enabled") is False:
                continue  # The CLI already disabled this registration.
            # Drop verified prune candidates before considering aliases for renamed servers.
            del servers[name], owned[name]
            changes[name] = None
            actions.append(f"[{label}] PRUNE  {name}")

    for name, spec in mcps.items():
        matched_name, cur = _find_matching_server(servers, name, spec, hermes=hermes)
        # An alias changing its own endpoint later in this run cannot satisfy this name.
        if (
            cur is not None
            and matched_name != name
            and matched_name in mcps
            and not _mcp_matches(cur, mcps[matched_name], hermes=hermes)
        ):
            matched_name, cur = None, None
        # Only re-enable a registration the Hermes CLI disabled during our own prune.
        if (cur is not None and _mcp_matches(cur, spec)
                and (cur.get("enabled") is False or cur.get("disabled") is True)
                and (not hermes or cur.get("auth") == spec.get("auth"))
                and not (hermes and matched_name == name and name in owned and cur.get("enabled") is False)):
            raise ConnectionConflict(f"{label}: review disabled server {matched_name} for {name}")
        if cur is not None and _mcp_matches(cur, spec, hermes=hermes):
            if matched_name != name and spec.get("canonical_name"):
                # Only migrate a single plain HTTP registration. Credentials, tool
                # permissions and external references can be tied to a server name.
                matches = [k for k, v in servers.items() if isinstance(v, dict) and _mcp_matches(v, spec)]
                if (label not in ("Codex", "Claude") or matched_name in mcps or name in servers
                        or len(matches) != 1 or spec.get("auth") or spec.get("auth_check")
                        or set(cur) - {"type", "url"} or cur.get("type", "http") != "http"):
                    raise ConnectionConflict(f"{label}: review alias {matched_name} before renaming to {name}")
                actions.append(f"[{label}] RENAME {matched_name} -> {name}")
                changes[matched_name] = None
                servers[name] = servers.pop(matched_name)
                changes[name] = servers[name]
                if matched_name in owned:
                    owned[name] = owned.pop(matched_name)
                continue
            alias = f" via '{matched_name}'" if matched_name != name else ""
            actions.append(f"[{label}] SKIP   {name} (in sync{alias})")
            continue
        # Never carry credentials supplied by the user over to a new endpoint or command.
        if cur and not _mcp_matches(cur, spec):
            extra = cur.keys() - _SAFE_CONNECTION_FIELDS
            # The Hermes writer removes the old auth mode on a transport switch.
            if hermes and spec["transport"] == "stdio" and cur.get("auth") == "oauth":
                extra.discard("auth")
            if extra:
                raise ConnectionConflict(f"{label} needs a review of connection settings before changing the target for {name}")
        verb = "UPDATE" if cur is not None else "ADD"
        actions.append(f"[{label}] {verb:<6} {name}")
        entry = _server_entry(label, spec, cur or {})
        if name not in servers or name in owned:
            owned[name] = _fingerprint(entry)
        servers[name] = changes[name] = entry

    if apply and changes:
        if label == "Codex":
            updated = _edit_toml(raw, changes)
        elif hermes:
            updated = yaml.safe_dump(data, sort_keys=False)
        else:
            updated = json.dumps(data, indent=2) + "\n"

        def completed(name: str) -> None:
            # A later command can fail. Only claim a fully written registration
            # that was already ours or was created in this batch.
            if changes[name] is None:
                owned[name] = _fingerprint({**before[name], "enabled": False})
            if name in owned:
                managed.setdefault(config_id, {})[name] = owned[name]

        if not hermes or not _apply_hermes_cli(cfg_path, before, changes, profile, completed):
            replace_file(cfg_path, original, updated)
    # Record ownership only once the file holds these entries.
    managed[config_id] = owned
    return actions


def startup_instruction(manifest: dict[str, Any], repo_root: Path, plat: str) -> str:
    command = "preflight" if manifest.get("preflight", {}).get("enabled") is True else "doctor"
    return (f"Before starting work, check drift with `{project_python_command(plat)} -m tooling {command} --quiet` "
            f"from `{repo_root}` and surface any warnings.")


def build_instructions_block(manifest: dict[str, Any], repo_root: Path = REPO_ROOT, plat: str | None = None) -> str:
    clis = (manifest.get("instructions") or {}).get("clis") or []
    lines = [
        MARKER_START,
        "## Agent Tooling",
        "",
        startup_instruction(manifest, repo_root, plat or detect_platform()),
        "",
        "Installed CLI conventions:",
    ]
    for item in clis:
        name = item.get("name", "")
        label = item.get("label", name)
        note = item.get("note", "")
        lines.append(f"- `{name}` ({label}): {note}")
    lines.append(MARKER_END)
    return "\n".join(lines) + "\n"


def upsert_marked_block(existing: str, block: str) -> str:
    pattern = re.compile(re.escape(MARKER_START) + r".*?" + re.escape(MARKER_END) + r"\n?", re.DOTALL)
    if pattern.search(existing):
        return pattern.sub(lambda _m: block, existing, count=1)
    sep = "\n" if existing and not existing.endswith("\n") else ""
    gap = "\n" if existing.strip() else ""
    return existing + sep + gap + block


InstructionChange = tuple[str, Path, bytes | None, str | None]


def block_hash(text: str) -> str | None:
    text = text.replace("\r\n", "\n")
    start, end = text.find(MARKER_START), text.find(MARKER_END)
    if start < 0 or end < start:
        return None
    return _fingerprint(text[start:end + len(MARKER_END)])


def remember_blocks(state: dict, changes: list[InstructionChange]) -> None:
    for _, path, original, update in changes:
        value = block_hash(update or (original or b"").decode("utf-8"))
        if value:
            state.setdefault("instruction_blocks", {})[_fingerprint(str(path))] = value


def instruction_changes(
    paths: dict[str, Path], manifest: dict[str, Any], repo_root: Path, plat: str,
    prefs: dict[str, str], home: Path | None,
) -> list[InstructionChange]:
    claude_dir = paths["claude"].parent
    if home is not None or not os.environ.get("CLAUDE_CONFIG_DIR"):
        claude_dir = claude_dir / ".claude"
    block = build_instructions_block(manifest, repo_root, plat)
    if prefs:
        block = block.replace(MARKER_END, "\n" + render(prefs, "cli") + "\n" + MARKER_END)
    targets = {
        paths["codex"].with_name("AGENTS.md"): ("Codex", block),
        claude_dir / "CLAUDE.md": ("Claude", block),
        paths["agy"].parent.parent / "GEMINI.md": ("Agy", block),
    }
    if manifest.get("preflight", {}).get("enabled") is True:
        from .hooks import has_hook, preflight_command

        for path, (label, _) in list(targets.items()):
            client = label.lower()
            if client == "agy":
                continue
            config = path.with_name("hooks.json" if client == "codex" else "settings.json")
            if has_hook(config, preflight_command(repo_root, plat, client)):
                reminder = "Tooling runs at session start. Surface any warnings that require action."
                targets[path] = (label, block.replace(startup_instruction(manifest, repo_root, plat), reminder, 1))
    hermes = paths["hermes"].parent
    disabled = manifest.get("disabled_clients", [])
    if prefs and "hermes" not in disabled:
        for soul in [hermes / "SOUL.md", *sorted((hermes / "profiles").glob("*/SOUL.md"))]:
            if soul.is_file() and not soul.is_symlink() and soul.resolve().is_relative_to(hermes.resolve()):
                reminder = ""
                if manifest.get("preflight", {}).get("enabled") is True:
                    reminder = startup_instruction(manifest, repo_root, plat) + "\n\n"
                targets[soul] = ("Hermes", f"{MARKER_START}\n{reminder}{render(prefs, 'agents')}\n{MARKER_END}\n")
    changes = []
    for path, (label, content) in targets.items():
        if label.lower() in disabled:
            continue
        original, existing = read_file(path)
        if prefs and (path.is_symlink() or path.resolve().is_relative_to(repo_root.resolve())):
            raise ValueError(f"Refusing private guidance in a linked file or tooling checkout: {path}")
        if (existing.count(MARKER_START) != existing.count(MARKER_END)
                or existing.count(MARKER_START) > 1
                or existing.find(MARKER_START) > existing.find(MARKER_END)):
            raise ValueError(f"Review ambiguous instruction markers in {path}")
        updated = upsert_marked_block(existing, content)
        changes.append((label, path, original, updated if updated != existing else None))
    return changes


def sync_instructions(changes: list[InstructionChange], apply: bool) -> list[str]:
    actions = []
    for label, path, original, updated in changes:
        if updated is None:
            actions.append(f"[{label} Instr] SKIP   {path} (in sync)")
            continue
        if apply:
            replace_file(path, original, updated)
        actions.append(f"[{label} Instr] {'WROTE' if apply else 'PLAN'}  {path}")
    return actions


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if is_junction:
        return is_junction(str(path))
    # Python 3.11 exposes the junction tag via lstat but lacks isjunction.
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return mount_tag is not None and getattr(path.lstat(), "st_reparse_tag", None) == mount_tag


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


def _replace_dir_link(dst: Path, src: Path, plat: str) -> None:
    # A failed mklink must leave the working link intact. Windows cannot
    # replace a directory junction in place, so keep it until the swap succeeds.
    with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
        staged = Path(tmp) / "replacement"
        _make_dir_link(staged, src, plat)
        if not _is_link_or_junction(dst):
            raise ValueError(f"Link changed during sync: {dst}")
        if plat != "win":
            os.replace(staged, dst)
            return
        previous = Path(tmp) / "previous"
        dst.rename(previous)
        try:
            staged.rename(dst)
        except OSError:
            previous.rename(dst)
            raise
        _unlink_dir_link(previous, plat)


def skill_profiles(manifest, config, key="hermes_skill_profiles"):
    if "hermes" in manifest.get("disabled_clients", []):
        return {}
    profiles = manifest.get(key, [])
    if not isinstance(profiles, list) or not all(isinstance(n, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", n)
                                                for n in profiles):
        raise ValueError("Expected a list of Hermes profile names")
    return {n: config.parent / "profiles" / n / "config.yaml" for n in profiles}


def external_dirs(skills: Any) -> list[str]:
    paths = skills.get("external_dirs", []) if isinstance(skills, dict) else None
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise ValueError("Invalid Hermes skills.external_dirs. Expected a list of paths.")
    return paths


def sync_hermes_external_dirs(
    cfg_path: Path,
    skill_sources: dict[str, dict[str, Any]],
    apply: bool,
    profile: str = "",
) -> list[str]:
    label = f"Hermes/{profile}" if profile else "Hermes"
    wanted = [
        (name, src["path"].resolve())
        for name, src in skill_sources.items()
        if src.get("hermes_external_dir") and src["path"].is_dir()
    ]
    if not wanted:
        return []
    if not cfg_path.exists():
        return [f"[{label}] SKIP   external_dirs (not installed)"]

    original, raw = read_file(cfg_path)
    data = parse_yaml(raw, "Hermes configuration") or {}
    skills_cfg = data.setdefault("skills", {})
    existing = external_dirs(skills_cfg)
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
        hermes_exe = shutil.which("hermes")
        native = hermes_config_path(Path.home(), detect_platform())
        if profile:
            native = native.parent / "profiles" / profile / "config.yaml"
        if hermes_exe and cfg_path == native:
            flags = ["-p", profile] if profile else []
            backup_file(cfg_path)
            subprocess.run([hermes_exe, *flags, "config", "set", "skills.external_dirs", json.dumps(updated)], check=True)
        else:
            skills_cfg["external_dirs"] = updated
            replace_file(cfg_path, original, yaml.safe_dump(data, sort_keys=False))

    return actions


def sync_skill_sources(
    skill_sources: dict[str, dict[str, Any]],
    plat: str,
    apply: bool,
    *, missing_only: bool = False,
) -> tuple[list[str], bool]:
    actions: list[str] = []
    pending: dict[Path, dict[Path, str]] = {}
    complete = True
    for name, src in skill_sources.items():
        src_path: Path = src["path"]
        if not src_path.is_dir():
            actions.append(f"[Skills:{name}] ERROR  missing source path ({src_path})")
            complete = False
            continue
        skills = discover_skills(src)
        if not skills:
            actions.append(f"[Skills:{name}] SKIP   no skills found in {src_path}")
            continue
        for target_dir in src["targets"]:
            # Resolve the parent only. Resolving an existing link would target its source.
            target = target_dir.resolve()
            for skill_name, skill_dir in skills:
                pending.setdefault(target / skill_name, {})[skill_dir.resolve()] = name

    for dst, sources in pending.items():
        if len(sources) > 1:
            actions.append(f"[Skills] CONFLICT {dst} (multiple sources: {', '.join(sources.values())})")
            complete = False
            continue
        skill_dir, name = next(iter(sources.items()))
        exists = os.path.lexists(dst)
        if exists:
            if not _is_link_or_junction(dst):
                actions.append(f"[Skills:{name}] CONFLICT {dst} (exists and is not a link)")
                complete = False
                continue
            if dst.resolve() == skill_dir:
                actions.append(f"[Skills:{name}] SKIP   {dst} (in sync)")
                continue
            if missing_only or skill_sources[name].get("locked"):
                actions.append(f"[Skills:{name}] CONFLICT {dst} (foreign link)")
                complete = False
                continue
        verb = "UPDATE" if exists else "LINK  "
        actions.append(f"[Skills:{name}] {verb} {dst}")
        if apply:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if exists:
                _replace_dir_link(dst, skill_dir, plat)
            else:
                _make_dir_link(dst, skill_dir, plat)
    return actions, complete


def run_sync(
    repo_root: Path = REPO_ROOT,
    plat: str | None = None,
    home: Path | None = None,
    apply: bool = False,
    prune: bool = False,
    skip_instructions: bool = False,
) -> int:
    # The lock spans the read, every client write and the final state commit.
    lock = FileLock(str(repo_root / STATE_FILE) + ".lock", timeout=60) if apply else nullcontext()
    with lock:
        return _sync(repo_root, plat or detect_platform(), home, apply, prune, skip_instructions)


def _sync(repo_root: Path, plat: str, home: Path | None, apply: bool, prune: bool, skip_instructions: bool) -> int:
    explicit_home = home
    paths = harness_paths(home, plat)
    home = home or Path.home()
    manifest = load_manifest(repo_root, pruning=prune)
    mcps = resolve_mcps(manifest, repo_root=repo_root, plat=plat)
    skill_sources = resolve_skill_sources(manifest, home=home, plat=plat)
    from .parity import plugin_rules, policy
    parity = policy(manifest)
    profiles = skill_profiles(manifest, paths["hermes"])
    mcp_profiles = skill_profiles(manifest, paths["hermes"], "hermes_mcp_profiles")
    state = load_sync_state(repo_root)
    complete = True

    if not skip_instructions:
        prefs = preferences(repo_root)
        changes = instruction_changes(paths, manifest, repo_root, plat, prefs, explicit_home)
        if prefs and apply:
            snapshot(home, prefs)

    mode = "APPLY" if apply else "DRY-RUN"
    print(f"=== Agent Tooling Sync ({mode}, platform={plat}) ===")
    print("Manifest MCPs:", ", ".join(mcps.keys()) or "(none)")
    if skill_sources:
        print("Skill sources:", ", ".join(skill_sources.keys()))
    print()

    lines: list[str] = []
    try:
        for key, label in (("hermes", "Hermes"), ("claude", "Claude"), ("codex", "Codex"), ("agy", "Agy")):
            if key in manifest.get("disabled_clients", []):
                continue
            lines.extend(sync_mcp_file(label, paths[key], mcps, state, prune=prune, apply=apply))

        for profile, config in mcp_profiles.items():
            lines.append(f"Hermes profile {profile}")
            lines.extend(sync_mcp_file("Hermes", config, mcps, state, prune=prune, apply=apply, profile=profile))

        if skill_sources:
            lines.append("")
            skill_actions, complete = sync_skill_sources(skill_sources, plat=plat, apply=apply)
            lines.extend(skill_actions)
            lines.extend(sync_hermes_external_dirs(paths["hermes"], skill_sources, apply=apply))
            for profile, config in profiles.items():
                locked = {k: v for k, v in skill_sources.items() if v.get("locked")}
                lines.extend(sync_hermes_external_dirs(config, locked, apply=apply, profile=profile))

        if complete:
            lines.extend(plugin_rules(home, paths, parity, skill_sources, apply=apply))

        if not skip_instructions:
            lines.append("")
            lines.extend(sync_instructions(changes, apply))
            if apply:
                remember_blocks(state, changes)
                state["instruction_paths"] = sorted(set(state.get("instruction_paths", [])) |
                                                    {_fingerprint(str(path)) for _, path, _, _ in changes})
        if complete:
            state["last_sync"] = dt.datetime.now(dt.timezone.utc).isoformat()
    finally:
        # A later step can fail after earlier files changed. Report and remember what was done.
        for line in lines:
            print(line)
        if apply:
            save_sync_state(state, repo_root=repo_root)
    return 0 if complete else 1
