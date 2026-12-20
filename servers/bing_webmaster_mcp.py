#!/usr/bin/env python
"""Read-only Bing Webmaster Tools stdio MCP server.

Reads BING_WEBMASTER_API_KEY from the environment or the repo's gitignored .env file.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

import requests
from mcp.server.mcpserver import MCPServer

if __package__:
    from .local_env import resolve_bing_key
else:
    from local_env import resolve_bing_key

BASE = "https://ssl.bing.com/webmaster/api.svc/json"
REPO_ROOT = Path(__file__).resolve().parent.parent
DATE_RE = re.compile(r"^/Date\((\d+)(?:[+-]\d+)?\)/$")

mcp = MCPServer("bing-webmaster")


def _load_key() -> str:
    try:
        key = resolve_bing_key(REPO_ROOT)
    except (OSError, ValueError):
        raise RuntimeError("Unable to read Bing configuration.") from None
    if not key:
        raise RuntimeError("BING_WEBMASTER_API_KEY missing from environment or .env")
    return key


def _clean(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items() if k != "__type"}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    if isinstance(obj, str):
        m = DATE_RE.match(obj)
        if m:
            ms = int(m.group(1))
            return dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc).date().isoformat()
    return obj


def _call(endpoint: str, **params: Any) -> str:
    key = _load_key()
    q = {"apikey": key, **{k: v for k, v in params.items() if v is not None}}
    try:
        resp = requests.get(f"{BASE}/{endpoint}", params=q, timeout=20)
    except requests.RequestException:
        # The request URL contains the API key.
        raise RuntimeError("Bing API request failed.") from None
    if not resp.ok:
        raise RuntimeError(f"Bing API HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        raise RuntimeError("Invalid JSON response from Bing API.") from None
    return json.dumps(_clean(data.get("d", data)), indent=2)


@mcp.tool()
def bing_list_sites() -> str:
    """List verified sites in Bing Webmaster Tools."""
    return _call("GetUserSites")


@mcp.tool()
def bing_query_stats(site_url: str) -> str:
    """Get search query clicks, impressions, and average position for a verified site (e.g. 'https://example.com/')."""
    return _call("GetQueryStats", siteUrl=site_url)


@mcp.tool()
def bing_page_stats(site_url: str) -> str:
    """Get page-level search clicks, impressions, and average position for a verified site."""
    return _call("GetPageStats", siteUrl=site_url)


@mcp.tool()
def bing_rank_traffic(site_url: str) -> str:
    """Get daily rank and traffic (clicks and impressions) history for a verified site."""
    return _call("GetRankAndTrafficStats", siteUrl=site_url)


@mcp.tool()
def bing_crawl_stats(site_url: str) -> str:
    """Get Bingbot crawl stats (2xx/3xx/4xx/5xx, blocked, crawled pages) for a verified site."""
    return _call("GetCrawlStats", siteUrl=site_url)


@mcp.tool()
def bing_crawl_issues(site_url: str) -> str:
    """Get crawl issues reported by Bing Webmaster Tools for a verified site."""
    return _call("GetCrawlIssues", siteUrl=site_url)


if __name__ == "__main__":
    mcp.run(transport="stdio")
