"""Account validation and private, serialized Google credential updates."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from filelock import FileLock
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

if __package__:
    from .local_env import is_reserved_name, token_base_dir
else:
    from local_env import is_reserved_name, token_base_dir


def validate_account(account: str) -> str:
    if (not account or account != account.strip() or account.endswith(".")
            or account.casefold() in {"all", "auto"} or not account.isprintable()
            or any(ch in account for ch in '/\\:,*?"<>|') or is_reserved_name(account)):
        raise ValueError("Use one account name without path separators or reserved names (all, auto).")
    return account


def token_path(account: str, *, base: Path | None = None) -> Path:
    """Use the request's resolved base while rechecking each account path."""
    if base is None:
        base = token_base_dir().resolve()
    folder = base / validate_account(account)
    path = folder / "google_token.json"
    if folder.resolve() != folder or path.is_symlink() or (path.exists() and path.stat().st_nlink > 1):
        raise ValueError("Use a regular account folder and token file inside the configured directory.")
    return path


def _write_credentials(path: Path, creds: Credentials) -> None:
    # mkstemp creates the file privately on the same filesystem as its destination.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".login-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(creds.to_json())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _account_lock(path: Path) -> FileLock:
    if os.name == "posix":
        path.parent.chmod(0o700)
    return FileLock(str(path.parent / ".login.lock"), timeout=60, mode=0o600)


def save_credentials(account: str, creds: Credentials) -> None:
    path = token_path(account)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _account_lock(path):
        _write_credentials(path, creds)


def read_credentials(account: str, *, base: Path | None = None) -> Credentials:
    path = token_path(account, base=base)
    if not path.is_file():
        raise FileNotFoundError("Google sign-in required.")
    with _account_lock(path):
        if os.name == "posix":
            path.chmod(0o600)
        creds = Credentials.from_authorized_user_file(str(path))
        if creds.expired or not creds.valid or not creds.token:
            creds.refresh(Request())
            _write_credentials(path, creds)
        return creds
