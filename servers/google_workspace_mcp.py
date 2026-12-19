#!/usr/bin/env python
"""Multi-account Google Workspace stdio MCP proxy.

Routes every call through Google's official remote Workspace MCP endpoints
(`https://*mcp.googleapis.com/mcp/v1self` by default, or `/mcp/v1`), never
direct Workspace REST APIs.

Multi-account behavior is enforced in code:
  - Read searches/lists (`search_*`, `list_*`, `suggest_*`) default to
    `account="all"`: query every configured account in parallel, return every
    account's results tagged with its account name.
  - ID-based reads (`get_*`, `read_*`, `download_*`) default to
    `account="auto"`: try accounts in order and fall back on 404 / not found.
  - Write / mutating tools require an explicit single account name so an agent
    cannot send mail or edit files under the wrong identity.

Account discovery (no hardcoded names or emails):
  1. $GOOGLE_ACCOUNTS comma-separated list (if set)
  2. Subdirectories under $GOOGLE_TOKEN_DIR (or ~/.config/agent-tooling/google)
     that contain `google_token.json`.

Endpoint selection:
  - $GOOGLE_MCP_ENDPOINT: "v1self" (default, for headless clients without form
    elicitation) or "v1". People API always uses "v1".
"""
from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("google-workspace")

DEFAULT_TOKEN_DIR = Path.home() / ".config" / "agent-tooling" / "google"
HTTP_TIMEOUT_SECONDS = 30

SERVICE_HOSTS: dict[str, str] = {
    "gmail": "https://gmailmcp.googleapis.com",
    "drive": "https://drivemcp.googleapis.com",
    "docs": "https://docsmcp.googleapis.com",
    "sheets": "https://sheetsmcp.googleapis.com",
    "slides": "https://slidesmcp.googleapis.com",
    "calendar": "https://calendarmcp.googleapis.com",
    "chat": "https://chatmcp.googleapis.com",
    "tasks": "https://tasksmcp.googleapis.com",
    "people": "https://people.googleapis.com",
}

FANOUT_PREFIXES = ("search_", "list_", "suggest_")
FALLBACK_PREFIXES = ("get_", "read_", "download_")
NOT_FOUND_MARKERS = ("not found", "404", "does not exist", "no such", "requested entity was not found")

_token_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _get_lock(account: str) -> threading.Lock:
    with _locks_guard:
        if account not in _token_locks:
            _token_locks[account] = threading.Lock()
        return _token_locks[account]


def token_base_dir() -> Path:
    return Path(os.environ["GOOGLE_TOKEN_DIR"]) if os.environ.get("GOOGLE_TOKEN_DIR") else DEFAULT_TOKEN_DIR


def token_path(account: str) -> Path:
    return token_base_dir() / account / "google_token.json"


def discover_accounts() -> list[str]:
    override = os.environ.get("GOOGLE_ACCOUNTS", "").strip()
    if override:
        return [a.strip() for a in override.split(",") if a.strip()]
    base = token_base_dir()
    if not base.exists():
        return []
    accounts = [
        p.name
        for p in sorted(base.iterdir())
        if p.is_dir() and (p / "google_token.json").is_file()
    ]
    return accounts


def endpoint_url(service: str, endpoint: str | None = None) -> str:
    svc = service.strip().lower()
    if svc not in SERVICE_HOSTS:
        valid = ", ".join(sorted(SERVICE_HOSTS))
        raise ValueError(f"Unknown service '{service}'. Valid services: {valid}")
    ep = (endpoint or os.environ.get("GOOGLE_MCP_ENDPOINT") or "v1self").strip().lstrip("/")
    if ep not in ("v1", "v1self"):
        raise ValueError(f"Invalid endpoint '{ep}'. Expected 'v1' or 'v1self'.")
    # People API MCP server only exposes /mcp/v1.
    if svc == "people":
        ep = "v1"
    return f"{SERVICE_HOSTS[svc]}/mcp/{ep}"


def _access_token(account: str) -> str:
    with _get_lock(account):
        path = token_path(account)
        if not path.exists():
            raise FileNotFoundError(
                f"Google OAuth token not found for account '{account}' at {path}. "
                f"Run `python -m tooling auth google --account {account} --preset workspace`."
            )
        creds = Credentials.from_authorized_user_file(str(path))
        if not creds.valid or creds.expired or not creds.token:
            creds.refresh(Request())
            path.write_text(creds.to_json(), encoding="utf-8")
        if not creds.token:
            raise RuntimeError(f"Failed to obtain access token for account '{account}'.")
        return creds.token


def _parse_mcp_response(resp: requests.Response) -> dict[str, Any]:
    ctype = (resp.headers.get("Content-Type") or "").lower()
    text = resp.text or ""
    if "text/event-stream" in ctype or text.lstrip().startswith("event:") or text.lstrip().startswith("data:"):
        data_lines = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
        for line in reversed(data_lines):
            if line and line != "[DONE]":
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue
        raise RuntimeError(f"Malformed SSE response from Google MCP (HTTP {resp.status_code}).")
    try:
        return resp.json()
    except ValueError as exc:
        raise RuntimeError(f"Non-JSON response from Google MCP (HTTP {resp.status_code}).") from exc


def _rpc_call(service: str, account: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    url = endpoint_url(service)
    token = _access_token(account)
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        payload["params"] = params
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=HTTP_TIMEOUT_SECONDS)
    if resp.status_code >= 400:
        snippet = (resp.text or "")[:400].replace(token, "[REDACTED]")
        raise RuntimeError(f"Google MCP HTTP {resp.status_code} ({service}/{account}): {snippet}")
    data = _parse_mcp_response(resp)
    if "error" in data and data["error"] is not None:
        err = data["error"]
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        code = err.get("code", "") if isinstance(err, dict) else ""
        raise RuntimeError(f"Google MCP error {code} ({service}/{account}): {msg}".strip())
    return data.get("result", {})


def _classify_tool(tool: str) -> str:
    """Return 'fanout', 'fallback', or 'write' based on Google's tool naming."""
    t = tool.strip().lower()
    if t.startswith(FANOUT_PREFIXES):
        return "fanout"
    if t.startswith(FALLBACK_PREFIXES):
        return "fallback"
    return "write"


def _is_not_found_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in NOT_FOUND_MARKERS)


def _is_tool_error_not_found(result: dict[str, Any]) -> bool:
    if not isinstance(result, dict) or not result.get("isError"):
        return False
    blob = json.dumps(result).lower()
    return any(marker in blob for marker in NOT_FOUND_MARKERS)


def _parse_arguments(arguments_json: str) -> dict[str, Any]:
    raw = (arguments_json or "").strip()
    if not raw:
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("arguments_json must be a JSON object.")
    return parsed


@mcp.tool()
def workspace_accounts() -> str:
    """List configured Google accounts and endpoint settings (never prints tokens)."""
    accounts = discover_accounts()
    ep = (os.environ.get("GOOGLE_MCP_ENDPOINT") or "v1self").strip()
    items = []
    for acct in accounts:
        path = token_path(acct)
        items.append({"account": acct, "token_present": path.is_file()})
    return json.dumps(
        {
            "endpoint": ep,
            "services": sorted(SERVICE_HOSTS),
            "accounts": items,
        },
        indent=2,
    )


@mcp.tool()
def workspace_list_tools(service: str, account: str = "") -> str:
    """List live tool names and schemas from an official Google Workspace MCP server."""
    accounts = discover_accounts()
    if not accounts:
        raise RuntimeError(
            f"No Google accounts found under {token_base_dir()}. "
            "Run `python -m tooling auth google --account <name> --preset workspace`."
        )
    target = account.strip() or accounts[0]
    if target not in accounts:
        raise ValueError(f"Unknown account '{target}'. Available: {', '.join(accounts)}")
    result = _rpc_call(service, target, "tools/list")
    return json.dumps({"service": service, "account": target, "endpoint": endpoint_url(service), "result": result}, indent=2)


@mcp.tool()
def workspace_call(
    service: str,
    tool: str,
    arguments_json: str = "{}",
    account: str = "auto",
) -> str:
    """Call a Google Workspace MCP tool with automatic multi-account routing.

    - Search/list/suggest tools default to fanning out across ALL configured accounts
      in parallel and returning results tagged by account.
    - Get/read/download tools default to trying accounts in order and falling back
      on not-found errors.
    - Write/mutating tools REQUIRE an explicit single account name.
    """
    accounts = discover_accounts()
    if not accounts:
        raise RuntimeError(
            f"No Google accounts found under {token_base_dir()}. "
            "Run `python -m tooling auth google --account <name> --preset workspace`."
        )

    args = _parse_arguments(arguments_json)
    kind = _classify_tool(tool)
    requested = (account or "auto").strip().lower()

    if requested in ("", "auto", "all"):
        if kind == "write":
            raise ValueError(
                f"Write tool '{tool}' requires an explicit account name. "
                f"Pass account= one of: {', '.join(accounts)}."
            )
        strategy = "fanout" if (requested == "all" or kind == "fanout") else "fallback"
    else:
        if account.strip() not in accounts:
            raise ValueError(f"Unknown account '{account}'. Available: {', '.join(accounts)}")
        result = _rpc_call(service, account.strip(), "tools/call", {"name": tool, "arguments": args})
        return json.dumps({"service": service, "tool": tool, "account": account.strip(), "result": result}, indent=2)

    if strategy == "fanout":
        outcomes: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=len(accounts)) as pool:
            futs = {
                pool.submit(_rpc_call, service, acct, "tools/call", {"name": tool, "arguments": args}): acct
                for acct in accounts
            }
            for fut in as_completed(futs):
                acct = futs[fut]
                try:
                    res = fut.result()
                    outcomes.append({"account": acct, "ok": not bool(res.get("isError")), "result": res})
                except Exception as exc:
                    outcomes.append({"account": acct, "ok": False, "error": str(exc)})
        # Preserve deterministic account order
        order = {acct: i for i, acct in enumerate(accounts)}
        outcomes.sort(key=lambda x: order[x["account"]])
        return json.dumps(
            {
                "service": service,
                "tool": tool,
                "strategy": "fanout",
                "accounts_checked": accounts,
                "results": outcomes,
            },
            indent=2,
        )

    # Sequential fallback for get_/read_/download_
    errors: list[dict[str, str]] = []
    for acct in accounts:
        try:
            res = _rpc_call(service, acct, "tools/call", {"name": tool, "arguments": args})
            if _is_tool_error_not_found(res):
                errors.append({"account": acct, "error": "not found"})
                continue
            return json.dumps(
                {
                    "service": service,
                    "tool": tool,
                    "strategy": "fallback",
                    "account": acct,
                    "accounts_checked": accounts[: accounts.index(acct) + 1],
                    "result": res,
                },
                indent=2,
            )
        except Exception as exc:
            if _is_not_found_error(exc):
                errors.append({"account": acct, "error": str(exc)})
                continue
            # Non-404 errors (e.g. missing scope on one account) still fall through
            # so a second account with access can answer; surfaced if all fail.
            errors.append({"account": acct, "error": str(exc)})
    return json.dumps(
        {
            "service": service,
            "tool": tool,
            "strategy": "fallback",
            "found": False,
            "accounts_checked": accounts,
            "errors": errors,
        },
        indent=2,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
