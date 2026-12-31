"""Load and merge manifest.yaml + optional gitignored manifest.local.yaml."""
from __future__ import annotations

import os
import platform as std_platform
from pathlib import Path
from typing import Any

from servers.local_env import load_env_file

REPO_ROOT = Path(__file__).resolve().parent.parent


def detect_platform() -> str:
    sys_name = std_platform.system().lower()
    if sys_name == "windows":
        return "win"
    if sys_name == "darwin":
        return "mac"
    if "microsoft" in std_platform.release().lower() or os.environ.get("WSL_DISTRO_NAME"):
        return "wsl"
    return "linux"


def venv_python(repo_root: Path = REPO_ROOT, plat: str | None = None) -> Path:
    plat = plat or detect_platform()
    if plat == "win":
        return repo_root / ".venv" / "Scripts" / "python.exe"
    return repo_root / ".venv" / "bin" / "python"


def project_python_command(plat: str) -> str:
    """Interpreter to show in instructions run from the repository root."""
    return r".\.venv\Scripts\python.exe" if plat == "win" else ".venv/bin/python"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def parse_yaml(text: str, label: str) -> Any:
    """Keep source excerpts and parser messages out of CLI diagnostics."""
    import yaml

    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise ValueError(f"Invalid YAML in {label}{where}.") from None


def _validate_servers(servers: Any) -> None:
    if not isinstance(servers, dict):
        raise ValueError("Expected a server mapping in the manifest.")
    for name, cfg in servers.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(cfg, dict):
            raise ValueError("Expected a named server with a settings mapping.")
        if not isinstance(cfg.get("enabled", True), bool):
            raise ValueError(f"Expected a boolean enabled flag for {name}.")


def local_settings(repo_root: Path) -> dict[str, Any]:
    path = repo_root / "manifest.local.yaml"
    data = parse_yaml(path.read_text(encoding="utf-8"), path.name) if path.exists() else None
    if data is not None and not isinstance(data, dict):
        raise ValueError("Expected local manifest settings.")
    return data or {}


def load_manifest(repo_root: Path = REPO_ROOT, *, pruning: bool = False) -> dict[str, Any]:
    base_path = repo_root / "manifest.yaml"
    data = parse_yaml(base_path.read_text(encoding="utf-8"), base_path.name)
    if not isinstance(data, dict) or (pruning and "mcp_servers" not in data):
        raise ValueError("Expected a base manifest with an explicit mcp_servers mapping before pruning.")
    _validate_servers(data.get("mcp_servers", {}))
    # Only a machine owner can opt into unattended writes.
    data.pop("preflight", None)
    local_data = local_settings(repo_root)
    if local_data:
        if local_data.get("mcp_servers") is None:
            local_data.pop("mcp_servers", None)
        _validate_servers(local_data.get("mcp_servers", {}))
        data = _deep_merge(data, local_data)
    if "google_client_id" in data:
        client = data["google_client_id"]
        if not isinstance(client, str) or not client.strip() or client != client.strip():
            raise ValueError("Expected a non-empty Google OAuth client ID.")
    app_managed = data.get("codex_app_managed_mcps", [])
    if not isinstance(app_managed, list) or any(
        not isinstance(name, str) or not name.strip() or name in data.get("mcp_servers", {}) for name in app_managed
    ):
        raise ValueError("codex_app_managed_mcps must list names outside mcp_servers")
    disabled = data.get("disabled_clients", [])
    if not isinstance(disabled, list) or any(x not in ("agy", "hermes") for x in disabled):
        raise ValueError("disabled_clients must be a list containing only agy or hermes")
    return data


# "runtime" has no effect but appears in existing local manifests.
MCP_KEYS = {"transport", "url", "auth", "auth_check", "description", "enabled", "script", "command", "args", "runtime", "canonical_name"}


def resolve_mcps(
    manifest: dict[str, Any],
    repo_root: Path = REPO_ROOT,
    plat: str | None = None,
) -> dict[str, dict[str, Any]]:
    plat = plat or detect_platform()
    py = str(venv_python(repo_root, plat))
    servers = manifest.get("mcp_servers", {})
    _validate_servers(servers)
    resolved: dict[str, dict[str, Any]] = {}
    for name, cfg in servers.items():
        if not cfg.get("enabled", True):
            continue
        unknown = sorted(str(key) for key in cfg.keys() - MCP_KEYS)
        if unknown:
            raise ValueError(f"Unsupported manifest settings for {name}: {', '.join(unknown)}. "
                             "Put environment variables and headers in the client config, or secrets in .env.")
        transport = cfg.get("transport") or ("http" if cfg.get("url") else "stdio")
        if transport not in ("http", "stdio"):
            raise ValueError(f"Unsupported transport for {name}")
        target = cfg.get("url") if transport == "http" else cfg.get("script") or cfg.get("command")
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"Missing connection target for {name}")
        if not isinstance(cfg.get("args", []), list):
            raise ValueError(f"Expected a list of arguments for {name}")
        if "canonical_name" in cfg and (transport != "http" or not isinstance(cfg["canonical_name"], bool)):
            raise ValueError(f"canonical_name requires an HTTP server and a boolean for {name}")
        if transport == "http":
            resolved[name] = {
                "canonical_name": cfg.get("canonical_name", False),
                "transport": "http",
                "url": str(cfg["url"]).strip(),
                "auth": cfg.get("auth"),
                "auth_check": cfg.get("auth_check"),
                "description": cfg.get("description", ""),
            }
        else:
            script = cfg.get("script")
            if script:
                cmd = py
                args = [str(repo_root / script), *(str(a) for a in (cfg.get("args") or []))]
            else:
                cmd = str(cfg["command"])
                args = [str(a) for a in (cfg.get("args") or [])]
            resolved[name] = {
                "transport": "stdio",
                "command": cmd,
                "args": args,
                "auth_check": cfg.get("auth_check"),
                "description": cfg.get("description", ""),
            }
    return resolved


def default_skill_targets(plat: str) -> list[str]:
    if plat == "win":
        return [
            ".agents/skills",
            ".claude/skills",
            ".codex/skills",
            ".gemini/antigravity/skills",
            ".gemini/antigravity-cli/skills",
        ]
    return [
        ".agents/skills",
        ".claude/skills",
        ".codex/skills",
        ".gemini/antigravity-cli/skills",
    ]


def _expand_path(raw: str, base: Path) -> Path:
    if raw == "~" or raw.startswith(("~/", "~\\")):
        return base / raw[2:]
    p = Path(str(raw)).expanduser()
    if p.is_absolute():
        return p
    return base / p


def _find_git_root(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def resolve_skill_sources(
    manifest: dict[str, Any],
    home: Path | None = None,
    plat: str | None = None,
) -> dict[str, dict[str, Any]]:
    home = home or Path.home()
    plat = plat or detect_platform()
    raw_sources = manifest.get("skill_sources") or {}
    resolved: dict[str, dict[str, Any]] = {}
    for name, cfg in raw_sources.items():
        if not isinstance(cfg, dict) or not cfg.get("enabled", True):
            continue
        raw_path = cfg.get("path")
        if not raw_path:
            continue
        src_path = _expand_path(str(raw_path), home)
        raw_targets = cfg.get("targets")
        target_list = list(raw_targets) if isinstance(raw_targets, list) else default_skill_targets(plat)
        targets = [_expand_path(str(t), home) for t in target_list]
        raw_repo = cfg.get("repo_root")
        repo_root = _expand_path(str(raw_repo), home) if raw_repo else _find_git_root(src_path)
        resolved[name] = {
            "path": src_path,
            "repo_root": repo_root,
            "prefix": str(cfg.get("prefix") or ""),
            "targets": targets,
            "hermes_external_dir": bool(cfg.get("hermes_external_dir", True)),
        }
    if manifest.get("skill_registry"):
        from .skills import sources
        locked = sources(manifest, home)
        if resolved.keys() & locked.keys():
            raise ValueError("Duplicate local and registry source names")
        resolved.update(locked)
    disabled = manifest.get("disabled_clients", [])
    for source in resolved.values():
        if "hermes" in disabled:
            source["hermes_external_dir"] = False
        if "agy" in disabled:
            source["targets"] = [p for p in source["targets"] if not p.is_relative_to(home / ".gemini")]
    return resolved


def discover_skills(source: dict[str, Any]) -> list[tuple[str, Path]]:
    """Return sorted (skill_name, skill_dir) pairs containing SKILL.md."""
    src_path: Path = source["path"]
    prefix: str = source.get("prefix") or ""
    if not src_path.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for entry in sorted(src_path.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        if prefix and not entry.name.startswith(prefix):
            continue
        if (entry / "SKILL.md").is_file():
            found.append((entry.name, entry))
    return found
