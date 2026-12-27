"""Local settings shared by the standalone servers and the CLI."""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_env_file(repo_root: Path = REPO_ROOT) -> dict[str, str]:
    path = repo_root / ".env"
    values = {}
    if path.is_file():
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("\"'")
    return values


def resolve_bing_key(repo_root: Path = REPO_ROOT) -> str:
    name = "BING_WEBMASTER_API_KEY"
    return os.environ.get(name, "").strip() or load_env_file(repo_root).get(name, "")


def token_base_dir(repo_root: Path = REPO_ROOT, home: Path | None = None) -> Path:
    home = home or Path.home()
    configured = os.environ.get("GOOGLE_TOKEN_DIR") or load_env_file(repo_root).get("GOOGLE_TOKEN_DIR")
    if not configured:
        return home / ".config" / "agent-tooling" / "google"
    path = Path(configured)
    if path.parts[:1] == ("~",):
        return home.joinpath(*path.parts[1:])
    path = path.expanduser()
    return path if path.is_absolute() else repo_root / path


# PureWindowsPath.is_reserved was removed in Python 3.15 and os.path.isreserved is Windows only.
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    device + digit for device in ("COM", "LPT") for digit in "123456789\u00b9\u00b2\u00b3"}


def is_reserved_name(name: str) -> bool:
    """True when Windows treats a single file or folder name as a device."""
    return name.partition(".")[0].partition(":")[0].rstrip(" ").upper() in _RESERVED_NAMES
