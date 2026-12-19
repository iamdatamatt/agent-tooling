"""Per-machine Google OAuth helper (GA4/GSC and Google Workspace MCP scopes)."""
from __future__ import annotations

import json
import os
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

# Backwards-compatible alias for callers expecting SCOPES.
SCOPES = GA4_GSC_SCOPES


def run_auth_google(account: str = "workspace", client_secrets: str = "", preset: str = "ga4_gsc") -> int:
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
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

    base = (
        Path(os.environ["GOOGLE_TOKEN_DIR"])
        if os.environ.get("GOOGLE_TOKEN_DIR")
        else (Path.home() / ".config" / "agent-tooling" / "google")
    )
    out = base / account / "google_token.json"
    out.parent.mkdir(parents=True, exist_ok=True)

    scopes = SCOPE_PRESETS[preset]
    flow = InstalledAppFlow.from_client_secrets_file(client_secrets, scopes)
    creds = flow.run_local_server(port=0)
    out.write_text(creds.to_json(), encoding="utf-8")
    data = json.loads(out.read_text(encoding="utf-8"))
    print(f"Saved Google OAuth token for '{account}' (preset={preset}) to {out} (scopes: {len(data.get('scopes', scopes))}).")
    return 0
