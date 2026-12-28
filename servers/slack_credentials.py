"""One local Slack user grant per OS account. No credentials in MCP configs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time

from filelock import FileLock
import requests

PUBLIC = {"channels:history", "search:read.public"}
PRIVATE = {"groups:history", "search:read.private"}
HINT = "Run python -m tooling auth slack in a private terminal."


def token_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".config" / "agent-tooling" / "slack" / "credentials.json"


def lock(path: Path) -> FileLock:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError(HINT)
    if os.name == "posix":
        path.parent.chmod(0o700)
    return FileLock(str(path.parent / "login.lock"), timeout=35, mode=0o600)


def save(path: Path, grant: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(grant, stream)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def exchange(app: dict, scopes: set[str], **form: str) -> dict:
    response = requests.post("https://slack.com/api/oauth.v2.user.access",
                             data={**app, **form}, timeout=20, allow_redirects=False)
    data = response.json()
    if response.status_code != 200 or not data.get("ok") or not data.get("access_token"):
        raise ValueError(HINT)
    granted = set(data["scope"].replace(",", " ").split())
    if granted != scopes or not data["team"]["id"] or not data["user_id"]:
        raise ValueError("Unexpected Slack workspace, user or scopes.")
    grant = dict(access_token=data["access_token"], team=data["team"]["id"],
                 user=data["user_id"], scopes=sorted(granted), client_id=app["client_id"])
    if data.get("expires_in"):
        grant.update(expires=time.time() + int(data["expires_in"]),
                     refresh_token=data["refresh_token"], client_secret=app["client_secret"])
    return grant


def identity(grant: dict) -> tuple[str, str, str]:
    return grant["client_id"], grant["team"], grant["user"]


def read_grant() -> dict:
    path = token_path()
    with lock(path):
        grant = json.loads(path.read_text(encoding="utf-8"))
        if grant.get("expires", float("inf")) <= time.time() + 90:
            app = {k: grant[k] for k in ("client_id", "client_secret")}
            updated = exchange(app, set(grant["scopes"]), grant_type="refresh_token",
                               refresh_token=grant["refresh_token"])
            if identity(grant) != identity(updated):
                raise ValueError(HINT)
            save(path, updated)
            return updated
        return grant
