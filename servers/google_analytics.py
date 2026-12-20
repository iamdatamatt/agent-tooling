#!/usr/bin/env python
"""GA4 + Google Search Console reads over plain REST (no grpc)."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from urllib.parse import quote

from google.auth.transport.requests import AuthorizedSession

if __package__:
    from .google_tokens import read_credentials, validate_account
else:
    from google_tokens import read_credentials, validate_account


def session(account: str) -> AuthorizedSession:
    account = validate_account(account)
    try:
        return AuthorizedSession(read_credentials(account))
    except FileNotFoundError:
        raise FileNotFoundError(
            "Google OAuth token missing. Run `python -m tooling auth google "
            "--account <name> --preset ga4_gsc --client-secrets <path>`."
        ) from None
    except Exception:
        raise RuntimeError("Could not load or refresh Google credentials.") from None


def request_json(method, url: str, **kwargs) -> str:
    try:
        resp = method(url, timeout=30, **kwargs)
    except Exception:
        # Transport and automatic credential refresh errors can include secrets.
        raise RuntimeError("Google API request failed.") from None
    if not resp.ok:
        raise RuntimeError(f"Google API HTTP {resp.status_code}")
    try:
        return json.dumps(resp.json(), indent=2)
    except ValueError:
        raise RuntimeError("Invalid JSON response from Google API.") from None


def list_properties(s: AuthorizedSession, page_token: str = "") -> str:
    params = {"pageToken": page_token} if page_token else {}
    return request_json(s.get, "https://analyticsadmin.googleapis.com/v1beta/accountSummaries", params=params)


def rolling_dates(days: int, *, gsc: bool = False) -> tuple[str, str]:
    """Both endpoints are inclusive. GA4 relative dates use the property's clock."""
    if days < 1:
        raise ValueError("days must be positive")
    if gsc:
        end = date.today() - timedelta(days=2)  # GSC lags ~2 days
        return (end - timedelta(days=days - 1)).isoformat(), end.isoformat()
    return ("today" if days == 1 else f"{days - 1}daysAgo"), "today"


def split(s: str) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default="workspace")
    sub = ap.add_subparsers(dest="cmd", required=True)
    props = sub.add_parser("properties")
    props.add_argument("--page-token", default="", help="Pass nextPageToken from the previous response.")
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
    if getattr(a, "days", 1) < 1:
        ap.error("--days must be positive")
    s = session(a.account)

    if a.cmd == "properties":
        print(list_properties(s, a.page_token))
    elif a.cmd in ("report", "realtime"):
        body: dict = {
            "dimensions": [{"name": d} for d in split(a.dims)],
            "metrics": [{"name": m} for m in split(a.metrics)],
            "limit": a.limit,
        }
        if a.cmd == "report":
            start, end = rolling_dates(a.days)
            body["dateRanges"] = [{"startDate": start, "endDate": end}]
            method = "runReport"
        else:
            method = "runRealtimeReport"
        url = f"https://analyticsdata.googleapis.com/v1beta/properties/{a.property_id}:{method}"
        print(request_json(s.post, url, json=body))
    elif a.cmd == "gsc-sites":
        print(request_json(s.get, "https://www.googleapis.com/webmasters/v3/sites"))
    elif a.cmd == "gsc-query":
        start, end = rolling_dates(a.days, gsc=True)
        body = {
            "startDate": start,
            "endDate": end,
            "dimensions": split(a.dims),
            "rowLimit": a.limit,
        }
        url = f"https://www.googleapis.com/webmasters/v3/sites/{quote(a.site, safe='')}/searchAnalytics/query"
        print(request_json(s.post, url, json=body))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, FileNotFoundError, ValueError) as exc:
        sys.exit(str(exc))
