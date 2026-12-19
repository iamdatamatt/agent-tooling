"""Unit tests for the multi-account Google Workspace MCP proxy."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "servers"))

import google_workspace_mcp as gws  # noqa: E402


class GoogleWorkspaceMcpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tok_dir = Path(self.tmp.name)
        for acct in ("personal", "workspace"):
            p = self.tok_dir / acct / "google_token.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_discover_accounts_and_override(self) -> None:
        with patch.dict(os.environ, {"GOOGLE_TOKEN_DIR": str(self.tok_dir)}, clear=False):
            os.environ.pop("GOOGLE_ACCOUNTS", None)
            self.assertEqual(gws.discover_accounts(), ["personal", "workspace"])

        with patch.dict(os.environ, {"GOOGLE_TOKEN_DIR": str(self.tok_dir), "GOOGLE_ACCOUNTS": "workspace, personal"}, clear=False):
            self.assertEqual(gws.discover_accounts(), ["workspace", "personal"])

    def test_endpoint_url_and_people_override(self) -> None:
        with patch.dict(os.environ, {"GOOGLE_MCP_ENDPOINT": "v1self"}, clear=False):
            self.assertEqual(gws.endpoint_url("gmail"), "https://gmailmcp.googleapis.com/mcp/v1self")
            self.assertEqual(gws.endpoint_url("people"), "https://people.googleapis.com/mcp/v1")
        with self.assertRaises(ValueError):
            gws.endpoint_url("unknown_service")

    def test_parse_mcp_response_json_and_sse(self) -> None:
        json_resp = MagicMock()
        json_resp.status_code = 200
        json_resp.headers = {"Content-Type": "application/json"}
        json_resp.text = '{"jsonrpc":"2.0","id":1,"result":{"ok":true}}'
        json_resp.json.return_value = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
        self.assertEqual(gws._parse_mcp_response(json_resp)["result"], {"ok": True})

        sse_resp = MagicMock()
        sse_resp.status_code = 200
        sse_resp.headers = {"Content-Type": "text/event-stream"}
        sse_resp.text = 'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"threads":[1]}}\n\n'
        self.assertEqual(gws._parse_mcp_response(sse_resp)["result"], {"threads": [1]})

    def test_fanout_search_tags_both_accounts_and_survives_partial_error(self) -> None:
        def fake_rpc(service, account, method, params=None):
            if account == "personal":
                return {"content": [{"type": "text", "text": "found in personal"}]}
            raise RuntimeError("HTTP 403 insufficient scope")

        with patch.dict(os.environ, {"GOOGLE_TOKEN_DIR": str(self.tok_dir)}, clear=False):
            with patch.object(gws, "_rpc_call", side_effect=fake_rpc):
                raw = gws.workspace_call("gmail", "search_threads", '{"query":"invoice"}')

        data = json.loads(raw)
        self.assertEqual(data["strategy"], "fanout")
        self.assertEqual(data["accounts_checked"], ["personal", "workspace"])
        self.assertEqual(len(data["results"]), 2)
        self.assertTrue(data["results"][0]["ok"])
        self.assertEqual(data["results"][0]["account"], "personal")
        self.assertFalse(data["results"][1]["ok"])
        self.assertEqual(data["results"][1]["account"], "workspace")

    def test_fallback_read_tries_second_account_on_not_found(self) -> None:
        calls = []

        def fake_rpc(service, account, method, params=None):
            calls.append(account)
            if account == "personal":
                raise RuntimeError("Google MCP HTTP 404 (gmail/personal): Not Found")
            return {"content": [{"type": "text", "text": "hello from workspace"}]}

        with patch.dict(os.environ, {"GOOGLE_TOKEN_DIR": str(self.tok_dir)}, clear=False):
            with patch.object(gws, "_rpc_call", side_effect=fake_rpc):
                raw = gws.workspace_call("gmail", "get_message", '{"messageId":"abc"}')

        data = json.loads(raw)
        self.assertEqual(calls, ["personal", "workspace"])
        self.assertEqual(data["strategy"], "fallback")
        self.assertEqual(data["account"], "workspace")
        self.assertEqual(data["accounts_checked"], ["personal", "workspace"])

    def test_fallback_reports_not_found_only_after_checking_all(self) -> None:
        def fake_rpc(service, account, method, params=None):
            return {"isError": True, "content": [{"type": "text", "text": "Entity was not found"}]}

        with patch.dict(os.environ, {"GOOGLE_TOKEN_DIR": str(self.tok_dir)}, clear=False):
            with patch.object(gws, "_rpc_call", side_effect=fake_rpc):
                raw = gws.workspace_call("drive", "read_file_content", '{"fileId":"missing"}')

        data = json.loads(raw)
        self.assertFalse(data["found"])
        self.assertEqual(data["accounts_checked"], ["personal", "workspace"])
        self.assertEqual(len(data["errors"]), 2)

    def test_write_tool_requires_explicit_account(self) -> None:
        with patch.dict(os.environ, {"GOOGLE_TOKEN_DIR": str(self.tok_dir)}, clear=False):
            for bad_acct in ("auto", "all", ""):
                with self.assertRaises(ValueError):
                    gws.workspace_call("gmail", "create_draft", '{}', account=bad_acct)

            with patch.object(gws, "_rpc_call", return_value={"draftId": "d1"}) as mock_rpc:
                raw = gws.workspace_call("gmail", "create_draft", '{}', account="workspace")
            data = json.loads(raw)
            self.assertEqual(data["account"], "workspace")
            mock_rpc.assert_called_once_with("gmail", "workspace", "tools/call", {"name": "create_draft", "arguments": {}})

    def test_rpc_call_redacts_token_on_http_error(self) -> None:
        secret_tok = "ya29.SUPER_SECRET_ACCESS_TOKEN"
        fake_resp = MagicMock()
        fake_resp.status_code = 401
        fake_resp.text = f"Invalid token {secret_tok}"

        with patch.object(gws, "_access_token", return_value=secret_tok):
            with patch.object(gws.requests, "post", return_value=fake_resp):
                with self.assertRaises(RuntimeError) as ctx:
                    gws._rpc_call("gmail", "workspace", "tools/list")
        self.assertNotIn(secret_tok, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
