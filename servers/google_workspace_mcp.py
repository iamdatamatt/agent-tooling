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
    `account="auto"`: try accounts in order until a read succeeds.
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
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
from mcp.server.mcpserver import MCPServer

if __package__:
    from .google_tokens import read_credentials, token_base_dir, token_path, validate_account
else:
    from google_tokens import read_credentials, token_base_dir, token_path, validate_account

mcp = MCPServer("google-workspace")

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
AUTH_HINT = (
    "Run `python -m tooling auth google --account <name> "
    "--preset workspace --client-secrets <path>`."
)


class WorkspaceError(RuntimeError):
    """Safe for display across account boundaries."""


class ResourceMissing(WorkspaceError):
    """The remote service reported a missing resource."""


def _account_base() -> Path:
    try:
        return token_base_dir().resolve()
    except (OSError, RuntimeError, ValueError):
        raise WorkspaceError("Cannot inspect Google accounts.") from None


def discover_accounts(base: Path | None = None, *, warnings: list[str] | None = None) -> list[str]:
    override = os.environ.get("GOOGLE_ACCOUNTS", "").strip()
    if override:
        override_names = (validate_account(a.strip()) for a in override.split(",") if a.strip())
        return list(dict.fromkeys(override_names))
    base = base or _account_base()
    names = []
    skipped = 0
    try:
        if not base.exists():
            return []
        for folder in sorted(base.iterdir()):
            try:
                if folder.is_symlink():
                    skipped += 1
                elif folder.is_dir() and token_path(folder.name, base=base).is_file():
                    names.append(folder.name)
            except (OSError, RuntimeError, ValueError):
                skipped += 1
    except OSError:
        raise WorkspaceError("Cannot inspect Google accounts.") from None
    if skipped:
        message = f"Skipped {skipped} invalid or inaccessible Google account {'entry' if skipped == 1 else 'entries'}."
        if warnings is not None:
            warnings.append(message)
        else:
            logging.getLogger(__name__).warning(message)
    return names


def _configured_accounts() -> tuple[Path, list[str]]:
    base = _account_base()
    accounts = discover_accounts(base)
    if not accounts:
        raise WorkspaceError(f"No Google accounts configured. {AUTH_HINT}")
    return base, accounts


def endpoint_url(service: str, endpoint: str | None = None) -> str:
    svc = service.strip().lower()
    if svc not in SERVICE_HOSTS:
        valid = ", ".join(sorted(SERVICE_HOSTS))
        raise ValueError(f"Unknown service. Valid services: {valid}")
    ep = (endpoint or os.environ.get("GOOGLE_MCP_ENDPOINT") or "v1self").strip().lstrip("/")
    if ep not in ("v1", "v1self"):
        raise ValueError("Invalid endpoint. Expected 'v1' or 'v1self'.")
    # People API MCP server only exposes /mcp/v1.
    if svc == "people":
        ep = "v1"
    return f"{SERVICE_HOSTS[svc]}/mcp/{ep}"


def _access_token(account: str, *, base: Path | None = None) -> str:
    try:
        token = read_credentials(account, base=base).token
    except FileNotFoundError:
        raise WorkspaceError(f"Google OAuth token missing. {AUTH_HINT}") from None
    except Exception:
        raise WorkspaceError("Could not load or refresh Google credentials.") from None
    if not token:
        raise WorkspaceError("Failed to obtain Google access token.")
    return token


def _parse_mcp_response(resp: requests.Response, request_id: int = 1) -> dict[str, Any]:
    ctype = (resp.headers.get("Content-Type") or "").lower()
    text = resp.text or ""
    if "text/event-stream" in ctype or text.lstrip().startswith(("event:", "data:")):
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        events = (
            "\n".join(line[5:].removeprefix(" ") for line in event.split("\n") if line.startswith("data:"))
            for event in text.split("\n\n")
        )
    else:
        events = (text,)
    for event in events:
        if not event or event == "[DONE]":
            continue
        try:
            data = json.loads(event)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("id") == request_id and (
            isinstance(data.get("result"), dict) or data.get("error") is not None
        ):
            return data
    raise WorkspaceError("Google MCP response lacked a valid reply for this request.")


def _missing(error: Any) -> bool:
    """Require a resource error, never a substring in arbitrary RPC metadata."""
    if not isinstance(error, dict):
        return False
    if error.get("code") not in (None, 404) or error.get("status") not in (None, "NOT_FOUND"):
        return False
    message = error.get("message")
    if error.get("isError"):
        content = error.get("content")
        if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict):
            return False
        message = content[0].get("text")
        if isinstance(message, str) and message.strip().casefold() in {"not found", "not found.", "not_found"}:
            return True
    if not message:
        return error.get("status") == "NOT_FOUND"
    return isinstance(message, str) and bool(re.fullmatch(
        r"(?:requested )?(?:entity|resource|message|file|document|event|item) "
        r"(?:(?:was |is )?not found|does not exist)\.?", message.strip(), re.I,
    ))


def _rpc_call(
    service: str, account: str, method: str, params: dict[str, Any] | None = None, *, base: Path | None = None,
) -> dict[str, Any]:
    url = endpoint_url(service)
    token = _access_token(account, base=base)
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        payload["params"] = params
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=HTTP_TIMEOUT_SECONDS)
    except requests.RequestException:
        raise WorkspaceError("Google MCP request failed.") from None
    if resp.status_code >= 400:
        # HTTP status describes the MCP endpoint. The tool may never have run.
        raise WorkspaceError(f"Google MCP HTTP {resp.status_code} [REDACTED]")
    data = _parse_mcp_response(resp, payload["id"])
    if data.get("error") is not None:
        if _missing(data["error"]):
            raise ResourceMissing("Google MCP resource not found.")
        raise WorkspaceError("Google MCP error [REDACTED]")
    result = data["result"]
    if result.get("isError"):
        # Keep tool failures in-band for callers without sharing the upstream body.
        message = "Resource not found" if _missing(result) else "Google tool failed [REDACTED]"
        return {"isError": True, "content": [{"type": "text", "text": message}]}
    return result


def _classify_tool(tool: str) -> str:
    """Return 'fanout', 'fallback', or 'write' based on Google's tool naming."""
    t = tool.strip().lower()
    if t.startswith(FANOUT_PREFIXES):
        return "fanout"
    if t.startswith(FALLBACK_PREFIXES):
        return "fallback"
    return "write"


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
    """List accounts and endpoint settings. Report skipped folders without paths or tokens."""
    base = _account_base()
    warnings: list[str] = []
    accounts = discover_accounts(base, warnings=warnings)
    ep = (os.environ.get("GOOGLE_MCP_ENDPOINT") or "v1self").strip()
    items = []
    try:
        for acct in accounts:
            items.append({"account": acct, "token_present": token_path(acct, base=base).is_file()})
    except OSError:
        raise WorkspaceError("Cannot inspect Google accounts.") from None
    return json.dumps(
        {
            "endpoint": ep,
            "services": sorted(SERVICE_HOSTS),
            "accounts": items,
            **({"warnings": warnings} if warnings else {}),
        },
        indent=2,
    )


@mcp.tool()
def workspace_list_tools(service: str, account: str = "", cursor: str = "") -> str:
    """List Workspace tools. Pass nextCursor as cursor to retrieve the next page."""
    base, accounts = _configured_accounts()
    target = account.strip() or accounts[0]
    if target not in accounts:
        raise ValueError("Unknown account. Use workspace_accounts to list configured accounts.")
    result = _rpc_call(service, target, "tools/list", {"cursor": cursor} if cursor else None, base=base)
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
    - Get/read/download tools default to trying accounts in order until a read succeeds.
    - Write/mutating tools REQUIRE an explicit single account name.
    """
    base, accounts = _configured_accounts()

    args = _parse_arguments(arguments_json)
    kind = _classify_tool(tool)
    requested = (account or "auto").strip().lower()

    if requested in ("", "auto", "all"):
        if kind == "write":
            raise ValueError(
                f"Write tool '{tool}' requires an explicit account name. "
                "Use workspace_accounts to list configured accounts."
            )
        strategy = "fanout" if (requested == "all" or kind == "fanout") else "fallback"
    else:
        if account.strip() not in accounts:
            raise ValueError("Unknown account. Use workspace_accounts to list configured accounts.")
        result = _rpc_call(service, account.strip(), "tools/call", {"name": tool, "arguments": args}, base=base)
        return json.dumps({"service": service, "tool": tool, "account": account.strip(), "result": result}, indent=2)

    if strategy == "fanout":
        outcomes: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=len(accounts)) as pool:
            futs = {
                pool.submit(_rpc_call, service, acct, "tools/call", {"name": tool, "arguments": args}, base=base): acct
                for acct in accounts
            }
            for fut in as_completed(futs):
                acct = futs[fut]
                try:
                    res = fut.result()
                    outcomes.append({"account": acct, "ok": not bool(res.get("isError")), "result": res})
                except Exception as exc:
                    message = str(exc) if isinstance(exc, WorkspaceError) else "Workspace request failed."
                    outcomes.append({"account": acct, "ok": False, "error": message})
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
    all_missing = True
    for index, acct in enumerate(accounts):
        try:
            res = _rpc_call(service, acct, "tools/call", {"name": tool, "arguments": args}, base=base)
        except Exception as exc:
            missing = isinstance(exc, ResourceMissing)
            message = str(exc) if isinstance(exc, WorkspaceError) else "Workspace request failed."
        else:
            if not res.get("isError"):
                return json.dumps(
                    {
                        "service": service,
                        "tool": tool,
                        "strategy": "fallback",
                        "account": acct,
                        "accounts_checked": accounts[: index + 1],
                        "result": res,
                    },
                    indent=2,
                )
            missing = _missing(res)
            message = "Resource not found" if missing else "Google tool failed."
        all_missing = all_missing and missing
        errors.append({"account": acct, "error": message})
    return json.dumps(
        {
            "service": service,
            "tool": tool,
            "strategy": "fallback",
            "found": False if all_missing else None,
            "status": "not_found" if all_missing else "incomplete",
            "accounts_checked": accounts,
            "errors": errors,
        },
        indent=2,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
