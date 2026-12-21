"""Private guidance shared by local agents and manually configured desktop apps."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import yaml


def preferences(repo: Path) -> dict[str, str]:
    # Only the local override may point outside the repository.
    local = repo / "manifest.local.yaml"
    if not local.is_file():
        return {}
    path = (yaml.safe_load(local.read_text(encoding="utf-8")) or {}).get("preferences_file")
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
            if name not in ("shared", "skydive", "claude-desktop", "cli", "agents"):
                raise ValueError
            if not isinstance(value, str) or not value.strip() or "agent-tooling-sync:" in value:
                raise ValueError
        return {k: v.strip() for k, v in data.items()}
    except (OSError, ValueError, TypeError, yaml.YAMLError):
        raise ValueError("Check preferences_file in manifest.local.yaml and its private YAML contents.") from None


def render(prefs: dict[str, str], target: str) -> str:
    if not prefs:
        raise ValueError("Set preferences_file in manifest.local.yaml first.")
    parts = [prefs["shared"]]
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
