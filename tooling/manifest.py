"""Load and merge manifest.yaml + optional gitignored manifest.local.yaml."""
from __future__ import annotations

import os
import platform as std_platform
from pathlib import Path
from typing import Any

import yaml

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


def load_env_file(repo_root: Path = REPO_ROOT) -> dict[str, str]:
    env_file = repo_root / ".env"
    values: dict[str, str] = {}
    if not env_file.exists():
        return values
    for line in env_file.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        values[k.strip()] = v.strip().strip("\"'")
    return values


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_manifest(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    base_path = repo_root / "manifest.yaml"
    data = yaml.safe_load(base_path.read_text(encoding="utf-8")) or {}
    local_path = repo_root / "manifest.local.yaml"
    if local_path.exists():
        local_data = yaml.safe_load(local_path.read_text(encoding="utf-8")) or {}
        data = _deep_merge(data, local_data)
    return data


def resolve_mcps(
    manifest: dict[str, Any],
    repo_root: Path = REPO_ROOT,
    plat: str | None = None,
) -> dict[str, dict[str, Any]]:
    plat = plat or detect_platform()
    py = str(venv_python(repo_root, plat))
    servers = manifest.get("mcp_servers") or {}
    resolved: dict[str, dict[str, Any]] = {}
    for name, cfg in servers.items():
        if not isinstance(cfg, dict) or not cfg.get("enabled", True):
            continue
        transport = cfg.get("transport") or ("http" if cfg.get("url") else "stdio")
        if transport == "http":
            resolved[name] = {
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
