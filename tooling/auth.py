"""Local Google OAuth and Bing Webmaster sign-in helpers."""
from __future__ import annotations

import json
from pathlib import Path

GA4_GSC_SCOPES = [
    "https://www.googleapis.com/auth/analytics.readonly",
    "https://www.googleapis.com/auth/webmasters.readonly",
]

WORKSPACE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/documents.readonly",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/presentations.readonly",
    "https://www.googleapis.com/auth/presentations",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/tasks",
    "https://www.googleapis.com/auth/contacts.readonly",
    "https://www.googleapis.com/auth/userinfo.profile",
]

SCOPE_PRESETS: dict[str, list[str]] = {
    "ga4_gsc": GA4_GSC_SCOPES,
    "workspace": WORKSPACE_SCOPES,
    "all": GA4_GSC_SCOPES + WORKSPACE_SCOPES,
}


def run_auth_google(account: str = "workspace", client_secrets: str = "", preset: str = "ga4_gsc",
                    expected_client: str | None = None) -> int:
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
        from servers.google_tokens import save_credentials, validate_account
    except ImportError:
        print(
            "Install `google-auth-oauthlib` in .venv to run the interactive browser OAuth flow, "
            "or copy an existing authorized user google_token.json into GOOGLE_TOKEN_DIR."
        )
        return 1

    if preset not in SCOPE_PRESETS:
        print(f"Unknown preset '{preset}'. Expected one of: {', '.join(sorted(SCOPE_PRESETS))}.")
        return 1

    if not client_secrets or not Path(client_secrets).exists():
        print("Pass --client-secrets <path-to-client_secret.json> downloaded from Google Cloud Console.")
        return 1

    try:
        validate_account(account)
    except ValueError as exc:
        print(exc)
        return 1

    scopes = SCOPE_PRESETS[preset]
    try:
        config = json.loads(Path(client_secrets).read_text(encoding="utf-8-sig"))
        if expected_client:
            client = config.get("installed") if "web" not in config else config.get("web")
            if "web" in config and "installed" in config:
                raise ValueError("Ambiguous Google OAuth configuration")
            if not isinstance(client, dict) or client.get("client_id") != expected_client:
                print("Google OAuth client does not match google_client_id. Check the client JSON.")
                return 1
        flow = InstalledAppFlow.from_client_config(config, scopes)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        print("Cannot read Google OAuth client configuration.")
        return 1
    creds = flow.run_local_server(port=0)
    save_credentials(account, creds)
    print(f"Saved Google sign-in (preset={preset}).")
    return 0


def run_auth_bing(repo_root: Path) -> int:
    """Validate a Bing key before filling the blank bootstrap field."""
    import getpass
    import os
    import re
    import subprocess
    import sys
    import warnings

    import requests

    from servers.bing_webmaster_mcp import BASE
    from servers.local_env import resolve_bing_key
    from .sync import replace_file

    path = repo_root / ".env"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            print("Expected a regular .env file. Check bootstrap first.")
            return 1
        raw = path.read_bytes()
        key = resolve_bing_key(repo_root)
        if not key:
            field = re.compile(r"(?m)^BING_WEBMASTER_API_KEY=(?=\r?$)")
            text = raw.decode("utf-8")
            if (len(field.findall(text)) != 1 or len(re.findall(r"(?m)^\s*BING_WEBMASTER_API_KEY\s*=", text)) != 1
                    or subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=repo_root).returncode):
                print("Expected one blank Bing field in a Git-ignored .env file.")
                return 1
            if not sys.stdin.isatty():
                print("Run tooling auth bing in an interactive terminal.")
                return 1
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass("Bing Webmaster API key (hidden): ").strip()
            if not re.fullmatch(r"[A-Za-z0-9._-]{16,256}", key):
                print("Unexpected key format. No changes made.")
                return 1
            updated = field.sub("BING_WEBMASTER_API_KEY=" + key, text)
        else:
            updated = None

        response = requests.get(f"{BASE}/GetUserSites", params={"apikey": key}, timeout=20, allow_redirects=False)
        if response.status_code != 200:
            print(f"Bing returned HTTP {response.status_code}. No changes made.")
            return 1
        sites = response.json()
        if not isinstance(sites.get("d") if isinstance(sites, dict) else sites, list):
            print("Bing returned an unexpected response. No changes made.")
            return 1
        if updated is not None:
            if os.name == "posix":
                path.chmod(0o600)
            replace_file(path, raw, updated, newline="")
        print("Bing site list verified." if updated is None else "Bing verified and key saved.")
        return 0
    except (OSError, ValueError, EOFError, getpass.GetPassWarning, requests.RequestException):
        # Request errors may include the API key in the URL.
        print("Bing setup failed. Check the connection and local file.")
        return 1
