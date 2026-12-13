#!/usr/bin/env python
"""Read-only GA4 + Google Search Console stdio MCP server.

Uses plain REST via google_analytics.py (no grpc).
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from mcp.server.mcpserver import MCPServer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from google_analytics import session, split  # noqa: E402

mcp = MCPServer("google-data")

VALID_GA4_MATCH_TYPES = {
    "EXACT",
    "BEGINS_WITH",
    "ENDS_WITH",
    "CONTAINS",
    "FULL_REGEXP",
    "PARTIAL_REGEXP",
}
VALID_GSC_OPERATORS = {
    "contains",
    "equals",
    "notContains",
    "notEquals",
    "includingRegex",
    "excludingRegex",
}


def _check_resp(resp) -> str:
    if not resp.ok:
        raise RuntimeError(f"Google API HTTP {resp.status_code}: {resp.text}")
    return json.dumps(resp.json(), indent=2)


def _parse_iso_date(value: str, label: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid {label} '{value}': expected YYYY-MM-DD") from exc


def _resolve_date_range(start_date: str, end_date: str, default_end: date) -> tuple[str, str]:
    if end_date and not start_date:
        raise ValueError("end_date requires start_date")
    start_d = _parse_iso_date(start_date, "start_date")
    end_d = _parse_iso_date(end_date, "end_date") if end_date else default_end
    if start_d > end_d:
        raise ValueError(f"start_date ({start_d.isoformat()}) must be <= end_date ({end_d.isoformat()})")
    return start_d.isoformat(), end_d.isoformat()


@mcp.tool()
def ga4_list_properties(account: str = "workspace") -> str:
    """List GA4 accounts and properties visible to the configured Google account."""
    s = session(account)
    return _check_resp(s.get("https://analyticsadmin.googleapis.com/v1beta/accountSummaries"))


@mcp.tool()
def ga4_report(
    property_id: str,
    days: int = 28,
    dimensions: str = "",
    metrics: str = "sessions",
    limit: int = 100,
    offset: int = 0,
    start_date: str = "",
    end_date: str = "",
    filter_field: str = "",
    filter_value: str = "",
    filter_match: str = "CONTAINS",
    dimension_filter_json: str = "",
    order_by: str = "",
    account: str = "workspace",
) -> str:
    """Run a GA4 Data API report for a numeric property ID (e.g. '123456789').

    Use start_date/end_date (YYYY-MM-DD) for fixed windows, or days for rolling windows.
    filter_match: EXACT, BEGINS_WITH, ENDS_WITH, CONTAINS, FULL_REGEXP, PARTIAL_REGEXP.
    dimension_filter_json accepts a raw GA4 FilterExpression JSON object for AND/OR filters.
    """
    if start_date or end_date:
        s_date, e_date = _resolve_date_range(start_date, end_date, date.today())
    else:
        s_date, e_date = f"{days}daysAgo", "today"

    dim_list = split(dimensions)
    met_list = split(metrics)

    body: dict[str, Any] = {
        "dimensions": [{"name": d} for d in dim_list],
        "metrics": [{"name": m} for m in met_list],
        "limit": limit,
        "offset": offset,
        "dateRanges": [{"startDate": s_date, "endDate": e_date}],
    }

    if dimension_filter_json and (filter_field or filter_value):
        raise ValueError("Use either filter_field/filter_value or dimension_filter_json, not both")

    if dimension_filter_json:
        try:
            body["dimensionFilter"] = json.loads(dimension_filter_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid dimension_filter_json: {exc}") from exc
    elif filter_field or filter_value:
        if not (filter_field and filter_value):
            raise ValueError("Both filter_field and filter_value are required together")
        match_type = filter_match.upper()
        if match_type not in VALID_GA4_MATCH_TYPES:
            raise ValueError(f"Invalid filter_match '{filter_match}'; expected one of {sorted(VALID_GA4_MATCH_TYPES)}")
        body["dimensionFilter"] = {
            "filter": {
                "fieldName": filter_field,
                "stringFilter": {
                    "matchType": match_type,
                    "value": filter_value,
                },
            }
        }

    if order_by:
        if order_by in met_list:
            body["orderBys"] = [{"metric": {"metricName": order_by}, "desc": True}]
        elif order_by in dim_list:
            body["orderBys"] = [{"dimension": {"dimensionName": order_by}, "desc": True}]
        else:
            raise ValueError(f"order_by '{order_by}' must be included in metrics or dimensions")

    s = session(account)
    url = f"https://analyticsdata.googleapis.com/v1beta/properties/{property_id}:runReport"
    return _check_resp(s.post(url, json=body))


@mcp.tool()
def ga4_realtime(
    property_id: str,
    dimensions: str = "",
    metrics: str = "activeUsers",
    limit: int = 100,
    account: str = "workspace",
) -> str:
    """Run a GA4 realtime report for a numeric property ID."""
    s = session(account)
    body = {
        "dimensions": [{"name": d} for d in split(dimensions)],
        "metrics": [{"name": m} for m in split(metrics)],
        "limit": limit,
    }
    url = f"https://analyticsdata.googleapis.com/v1beta/properties/{property_id}:runRealtimeReport"
    return _check_resp(s.post(url, json=body))


@mcp.tool()
def gsc_list_sites(account: str = "workspace") -> str:
    """List Google Search Console sites visible to the configured Google account."""
    s = session(account)
    return _check_resp(s.get("https://www.googleapis.com/webmasters/v3/sites"))


@mcp.tool()
def gsc_query(
    site: str,
    days: int = 28,
    dimensions: str = "query",
    limit: int = 25,
    start_row: int = 0,
    start_date: str = "",
    end_date: str = "",
    page_filter: str = "",
    page_operator: str = "contains",
    query_filter: str = "",
    query_operator: str = "contains",
    device: str = "",
    country: str = "",
    search_type: str = "web",
    data_state: str = "final",
    account: str = "workspace",
) -> str:
    """Query Google Search Console search analytics for a site (e.g. 'sc-domain:example.com').

    Use start_date/end_date (YYYY-MM-DD) for exact windows (skips the 2-day lag offset).
    Operators: contains, equals, notContains, notEquals, includingRegex, excludingRegex.
    """
    if start_date or end_date:
        s_date, e_date = _resolve_date_range(start_date, end_date, date.today())
    else:
        end = date.today() - timedelta(days=2)  # GSC lags ~2 days
        start = end - timedelta(days=days)
        s_date, e_date = start.isoformat(), end.isoformat()

    filters: list[dict[str, str]] = []
    if page_filter:
        if page_operator not in VALID_GSC_OPERATORS:
            raise ValueError(f"Invalid page_operator '{page_operator}'; expected one of {sorted(VALID_GSC_OPERATORS)}")
        filters.append({"dimension": "page", "operator": page_operator, "expression": page_filter})
    if query_filter:
        if query_operator not in VALID_GSC_OPERATORS:
            raise ValueError(f"Invalid query_operator '{query_operator}'; expected one of {sorted(VALID_GSC_OPERATORS)}")
        filters.append({"dimension": "query", "operator": query_operator, "expression": query_filter})
    if device:
        filters.append({"dimension": "device", "operator": "equals", "expression": device.upper()})
    if country:
        filters.append({"dimension": "country", "operator": "equals", "expression": country.lower()})

    body: dict[str, Any] = {
        "startDate": s_date,
        "endDate": e_date,
        "dimensions": split(dimensions),
        "rowLimit": limit,
        "startRow": start_row,
        "type": search_type,
        "dataState": data_state,
    }
    if filters:
        body["dimensionFilterGroups"] = [{"groupType": "and", "filters": filters}]

    s = session(account)
    url = f"https://www.googleapis.com/webmasters/v3/sites/{quote(site, safe='')}/searchAnalytics/query"
    return _check_resp(s.post(url, json=body))


if __name__ == "__main__":
    mcp.run(transport="stdio")
