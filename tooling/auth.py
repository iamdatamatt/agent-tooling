"""Per-machine Google OAuth helper (GA4/GSC and Google Workspace MCP scopes)."""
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
