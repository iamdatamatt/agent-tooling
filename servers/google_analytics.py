#!/usr/bin/env python
"""GA4 + Google Search Console reads over plain REST (no grpc).

Reads OAuth tokens from:
  1. $GOOGLE_TOKEN_DIR/<account>/google_token.json (if set)
  2. ~/.config/agent-tooling/google/<account>/google_token.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials

DEFAULT_TOKEN_DIR = Path.home() / ".config" / "agent-tooling" / "google"


def token_path(account: str) -> Path:
    base = Path(os.environ["GOOGLE_TOKEN_DIR"]) if os.environ.get("GOOGLE_TOKEN_DIR") else DEFAULT_TOKEN_DIR
    return base / account / "google_token.json"


def session(account: str) -> AuthorizedSession:
    path = token_path(account)
    if not path.exists():
        raise FileNotFoundError(
            f"Google OAuth token not found at {path}. Run `python -m tooling auth google --account {account}`."
        )
    creds = Credentials.from_authorized_user_file(str(path))
    if creds.expired or not creds.valid:
        creds.refresh(Request())
        path.write_text(creds.to_json(), encoding="utf-8")
    return AuthorizedSession(creds)


def show(resp) -> None:
    if not resp.ok:
        print(resp.text, file=sys.stderr)
        sys.exit(1)
    print(json.dumps(resp.json(), indent=2))


def split(s: str) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default="workspace")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("properties")
    sub.add_parser("gsc-sites")
    for name in ("report", "realtime"):
        p = sub.add_parser(name)
        p.add_argument("property_id")
        p.add_argument("--dims", default="")
        p.add_argument("--metrics", default="sessions")
        p.add_argument("--limit", type=int, default=100)
        if name == "report":
            p.add_argument("--days", type=int, default=28)
    g = sub.add_parser("gsc-query")
    g.add_argument("site")
    g.add_argument("--days", type=int, default=28)
    g.add_argument("--dims", default="query")
    g.add_argument("--limit", type=int, default=25)
    a = ap.parse_args()
    s = session(a.account)

    if a.cmd == "properties":
        show(s.get("https://analyticsadmin.googleapis.com/v1beta/accountSummaries"))
    elif a.cmd in ("report", "realtime"):
        body: dict = {
            "dimensions": [{"name": d} for d in split(a.dims)],
            "metrics": [{"name": m} for m in split(a.metrics)],
            "limit": a.limit,
        }
        if a.cmd == "report":
            body["dateRanges"] = [{"startDate": f"{a.days}daysAgo", "endDate": "today"}]
            method = "runReport"
        else:
            method = "runRealtimeReport"
        url = f"https://analyticsdata.googleapis.com/v1beta/properties/{a.property_id}:{method}"
        show(s.post(url, json=body))
    elif a.cmd == "gsc-sites":
        show(s.get("https://www.googleapis.com/webmasters/v3/sites"))
    elif a.cmd == "gsc-query":
        end = date.today() - timedelta(days=2)  # GSC lags ~2 days
        start = end - timedelta(days=a.days)
        body = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "dimensions": split(a.dims),
            "rowLimit": a.limit,
        }
        url = f"https://www.googleapis.com/webmasters/v3/sites/{quote(a.site, safe='')}/searchAnalytics/query"
        show(s.post(url, json=body))


if __name__ == "__main__":
    main()
