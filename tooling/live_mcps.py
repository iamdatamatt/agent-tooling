"""Opt-in client discovery. Keep provider errors, tool content and URLs out of reports."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .parity import probe


def codex_status(home: Path) -> dict[str, str]:
    exe = shutil.which("codex.cmd" if os.name == "nt" else "codex") or "codex"
    init = dict(id=1, method="initialize", params=dict(clientInfo=dict(name="inventory", version="1.0"),
                                                      capabilities=dict(experimentalApi=True)))
    query = dict(id=2, method="mcpServerStatus/list", params=dict(limit=100, detail="toolsAndAuthOnly"))
    result = probe([exe, "app-server"], [(init, lambda d: d.get("id") == 1),
                                         (query, lambda d: d.get("id") == 2)], home, timeout=60)["result"]
    if result.get("nextCursor"):
        raise ValueError("Incomplete MCP inventory")
    statuses = {}
    for entry in result["data"]:
        name = entry["name"]
        state = entry.get("runtimeStatus")
        if name in statuses:
            status = "ambiguous registration"
        elif entry.get("authStatus") == "notLoggedIn" or state == "authenticationRequired":
            status = "authentication required"
        elif entry.get("toolsError") or state not in (None, "connected"):
            status = "discovery failed"
        elif not isinstance(entry.get("tools"), dict) or not entry["tools"]:
            status = "no tools discovered"
        else:
            status = "connected"
        statuses[name] = status
    return statuses


def claude_status(home: Path) -> dict[str, str]:
    # Claude currently exposes a human-readable list. Never echo unparsed lines.
    output = subprocess.run(["claude", "mcp", "list"], cwd=home, timeout=60, check=True,
                            capture_output=True, stdin=subprocess.DEVNULL, encoding="utf-8",
                            env={**os.environ, "NO_COLOR": "1"}).stdout
    statuses = {}
    for line in output.splitlines():
        name, sep, rest = line.partition(": ")
        if not sep or " - " not in rest or not re.fullmatch(r"[A-Za-z0-9_.:-]+", name):
            continue
        detail = rest.rsplit(" - ", 1)[1].strip()
        if name in statuses:
            status = "ambiguous registration"
        elif detail in ("✔ Connected", "✓ Connected", "√ Connected", "Connected"):
            status = "connected"
        elif "Needs authentication" in detail:
            status = "authentication required"
        elif "Not checked" in detail:
            status = "not checked by Claude"
        else:
            status = "unverified"
        statuses[name] = status
    return statuses


def check(client: str, names: dict[str, str], home: Path) -> tuple[list[str], list[str]]:
    statuses = {"codex": codex_status, "claude": claude_status}[client](home)
    failures = []
    for name, actual in names.items():
        status = statuses.get(actual, "missing from live inventory")
        if status != "connected":
            failures.append(f"{client}: {name} {status}")
    summary = [f"{client}: {len(names) - len(failures)}/{len(names)} managed MCPs passed live discovery"]
    others = sorted(k for k in statuses.keys() - set(names.values()) if re.fullmatch(r"[A-Za-z0-9_.:-]+", k))
    if others:
        summary.append(f"{client}: additional client registrations (including plugins or disabled): {', '.join(others)}")
    return failures, summary
