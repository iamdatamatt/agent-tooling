"""Private guidance shared by local agents and manually configured desktop apps."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile

import yaml

from .manifest import parse_yaml


def preferences(repo: Path) -> dict[str, str]:
    # Only the local override may point outside the repository.
    local = repo / "manifest.local.yaml"
    if not local.is_file():
        return {}
    path = (parse_yaml(local.read_text(encoding="utf-8"), local.name) or {}).get("preferences_file")
    if path is None:
        return {}
    try:
        source = Path(path).expanduser()
        if not source.is_absolute():
            raise ValueError
        data = yaml.safe_load(source.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not data.get("shared"):
            raise ValueError
        for name, value in data.items():
            if name not in ("shared", "skydive", "claude-desktop", "cli", "agents", "branch_prefix", "pull_request"):
                raise ValueError
            if not isinstance(value, str) or not value.strip() or "agent-tooling-sync:" in value:
                raise ValueError
        if "branch_prefix" in data and not re.fullmatch(r"(?:[A-Za-z0-9_][A-Za-z0-9_-]*/)+", data["branch_prefix"]):
            raise ValueError
        return {k: v.strip() for k, v in data.items()}
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        raise ValueError("Check preferences_file in manifest.local.yaml and its private YAML contents.") from None


def render(prefs: dict[str, str], target: str) -> str:
    if not prefs:
        raise ValueError("Set preferences_file in manifest.local.yaml first.")
    parts = [prefs["shared"]]
    if prefix := prefs.get("branch_prefix"):
        parts.append(f"Always start new code branch names with `{prefix}`. Use a short, descriptive kebab-case suffix.")
    if body := prefs.get("pull_request"):
        parts.append(body)
    if target == "shared":
        return "\n\n".join(parts)
    if target == "cli":
        parts.append(prefs.get("agents", ""))
    parts.append(prefs.get(target, ""))
    return "\n\n".join(filter(None, parts))


def snapshot(home: Path, prefs: dict[str, str]) -> Path:
    content = yaml.safe_dump(prefs, allow_unicode=True).encode()
    folder = home / ".config" / "agent-tooling" / "backups"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"preferences-{hashlib.sha256(content).hexdigest()[:16]}.yaml"
    if target.exists() and target.read_bytes() == content:
        return target
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
        tmp.write(content)
    os.replace(tmp.name, target)
    return target


def copy_text(text: str, plat: str) -> None:
    if plat in ("win", "wsl"):
        # Keep the instructions out of process arguments and preserve Unicode.
        cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
               "[Console]::InputEncoding = [Text.Encoding]::UTF8; Set-Clipboard -Value ([Console]::In.ReadToEnd())"]
    elif plat == "mac":
        cmd = ["pbcopy"]
    elif shutil.which("wl-copy"):
        cmd = ["wl-copy"]
    else:
        cmd = ["xclip", "-selection", "clipboard"]
    subprocess.run(cmd, input=text.encode(), check=True, timeout=10)
