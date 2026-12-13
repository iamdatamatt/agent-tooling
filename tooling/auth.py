"""Per-machine Google OAuth helper (read-only GA4 + Search Console scopes)."""
from __future__ import annotations

import json
import os
from pathlib import Path

SCOPES = [
    "https://www.googleapis.com/auth/analytics.readonly",
    "https://www.googleapis.com/auth/webmasters.readonly",
]


def run_auth_google(account: str = "workspace", client_secrets: str = "") -> int:
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        print(
            "Install `google-auth-oauthlib` in .venv to run the interactive browser OAuth flow, "
            "or copy an existing authorized user google_token.json into GOOGLE_TOKEN_DIR."
        )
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

    flow = InstalledAppFlow.from_client_secrets_file(client_secrets, SCOPES)
    creds = flow.run_local_server(port=0)
    out.write_text(creds.to_json(), encoding="utf-8")
    data = json.loads(out.read_text(encoding="utf-8"))
    print(f"Saved Google OAuth token for '{account}' to {out} (scopes: {len(data.get('scopes', SCOPES))}).")
    return 0
