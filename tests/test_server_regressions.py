"""Offline regression coverage for server request construction and error handling."""
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from servers import bing_webmaster_mcp as bing
from servers import google_analytics as analytics
from servers import google_data_mcp as data
from servers import google_workspace_mcp as workspace
from servers import google_tokens, local_env


def response(text, status=200, content_type="application/json"):
    return SimpleNamespace(text=text, status_code=status, ok=status < 400, headers={"Content-Type": content_type})


class ServerRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tokens = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, GOOGLE_TOKEN_DIR=str(self.tokens), GOOGLE_MCP_ENDPOINT="v1self"))

    def test_bing_errors_hide_request_url_and_body(self):
        for reply in (requests.ConnectionError("?apikey=fixture"), response("fixture", 401)):
            with patch.object(bing, "_load_key", return_value="fixture"), patch.object(
                bing.requests, "get", side_effect=[reply]
            ), self.assertRaises(RuntimeError) as caught:
                bing.bing_list_sites()
            self.assertNotIn("fixture", str(caught.exception))

    @patch.dict(os.environ, {"BING_WEBMASTER_API_KEY": "", "GOOGLE_TOKEN_DIR": ""})
    def test_servers_use_shared_settings(self):
        settings = "BING_WEBMASTER_API_KEY=old\nBING_WEBMASTER_API_KEY = fixture\nGOOGLE_TOKEN_DIR=test-accounts"
        with patch.object(Path, "is_file", return_value=True), patch.object(Path, "read_text", return_value=settings):
            self.assertEqual(bing._load_key(), "fixture")
            self.assertEqual(workspace.token_base_dir(), local_env.REPO_ROOT / "test-accounts")

    def test_both_google_servers_use_shared_refresh_helper(self):
        self.assertIs(analytics.read_credentials, google_tokens.read_credentials)
        self.assertIs(workspace.read_credentials, google_tokens.read_credentials)
        for module, load in ((analytics, analytics.session), (workspace, workspace._access_token)):
            with patch.object(module, "read_credentials", side_effect=OSError("/fixture")), self.assertRaises(
                RuntimeError
            ) as caught:
                load("a")
            self.assertNotIn("/fixture", str(caught.exception))

    @patch.object(workspace, "_access_token", return_value="fixture")
    def test_workspace_errors_hide_echoed_credentials(self, _token):
        for reply in (
            response("x" * 395 + "fixture", 401),
            response('{"id":1,"error":{"message":"fixture"}}'),
            requests.ConnectionError("fixture"),
        ):
            with patch.object(workspace.requests, "post", side_effect=[reply]), self.assertRaises(RuntimeError) as caught:
                workspace._rpc_call("gmail", "a", "tools/list")
            self.assertNotIn("fixtu", str(caught.exception))
        reply = response('{"id":1,"result":{"isError":true,"content":[{"text":"fixture"}]}}')
        with patch.object(workspace.requests, "post", return_value=reply):
            result = workspace._rpc_call("gmail", "a", "tools/call")
        self.assertTrue(result["isError"])
        self.assertNotIn("fixture", json.dumps(result))

    def test_sse_events_match_request_id(self):
        reply = response(
            'data: {"id":2,"result":{}}\r\n\r\n'
            'event: message\r\ndata: {"id":1,\r\ndata: "result":{"ok":true}}\r\n\r\n'
            'data: {"method":"notifications/progress"}\r\n\r\n',
            content_type="text/event-stream",
        )
        self.assertEqual(workspace._parse_mcp_response(reply)["result"], {"ok": True})
        with self.assertRaises(RuntimeError):
            workspace._parse_mcp_response(reply, 3)

    @patch.dict(os.environ, {"GOOGLE_ACCOUNTS": "a,a, b"})
    def test_fallback_and_fanout_try_each_account_once(self):
        denied = {"isError": True, "content": [{"text": "insufficient scope"}]}
        with patch.object(workspace, "_rpc_call", side_effect=[denied, {"ok": True}]):
            result = json.loads(workspace.workspace_call("gmail", "get_message"))
        self.assertEqual(result["account"], "b")
        self.assertEqual(result["accounts_checked"], ["a", "b"])
        with patch.object(workspace, "_rpc_call", return_value={}) as rpc:
            result = json.loads(workspace.workspace_call("gmail", "list_messages"))
        self.assertEqual(rpc.call_count, 2)
        self.assertEqual(result["accounts_checked"], ["a", "b"])

    @patch.dict(os.environ, {"GOOGLE_ACCOUNTS": "a,b"})
    def test_failed_reads_are_distinct_from_confirmed_absence(self):
        missing = {"isError": True, "content": [{"text": "not found"}]}
        for second, found in ((missing, False), (TimeoutError("fixture"), None)):
            with patch.object(workspace, "_rpc_call", side_effect=[missing, second]):
                result = json.loads(workspace.workspace_call("gmail", "get_message"))
            self.assertIs(result["found"], found)
            self.assertEqual(len(result["errors"]), 2)
            self.assertNotIn("fixture", json.dumps(result))

    def test_account_validation_precedes_credential_loading(self):
        for account in ("all", "AuTo", "../other", "/absolute", "bad\\name"):
            with patch.dict(os.environ, {"GOOGLE_ACCOUNTS": account}), self.assertRaises(ValueError):
                workspace.discover_accounts()
            with patch.object(analytics, "read_credentials") as read, self.assertRaises(ValueError):
                analytics.session(account)
            read.assert_not_called()

    def test_missing_credentials_give_actionable_hints(self):
        for module, load in ((analytics, analytics.session), (workspace, workspace._access_token)):
            with patch.object(module, "read_credentials", side_effect=FileNotFoundError("/fixture")), self.assertRaises(
                (FileNotFoundError, RuntimeError)
            ) as caught:
                load("a")
            self.assertIn("--client-secrets", str(caught.exception))
            self.assertIn("--preset", str(caught.exception))
            self.assertIn("--account <name>", str(caught.exception))
            self.assertNotIn("/fixture", str(caught.exception))

    @patch.dict(os.environ, {"GOOGLE_ACCOUNTS": "a"})
    def test_workspace_cursor(self):
        with patch.object(workspace, "_rpc_call", return_value={"tools": []}) as rpc:
            workspace.workspace_list_tools("gmail", cursor="next")
        rpc.assert_called_once_with("gmail", "a", "tools/list", {"cursor": "next"}, base=self.tokens)

    @patch.object(data, "session")
    def test_inclusive_windows(self, session):
        session.return_value.post.return_value.json.return_value = {}
        for days, expected in ((1, "today"), (28, "27daysAgo")):
            data.ga4_report("123", days=days)
            body = session.return_value.post.call_args.kwargs["json"]
            self.assertEqual(body["dateRanges"], [{"startDate": expected, "endDate": "today"}])
            data.gsc_query("sc-domain:example.com", days=days)
            body = session.return_value.post.call_args.kwargs["json"]
            span = date.fromisoformat(body["endDate"]) - date.fromisoformat(body["startDate"])
            self.assertEqual(span.days + 1, days)
        for report in (data.ga4_report, data.gsc_query):
            with self.assertRaises(ValueError):
                report("123", days=0)

    def test_property_tokens_cli_and_mcp(self):
        client = Mock()
        client.get.return_value.json.return_value = {"nextPageToken": "next"}
        with patch.object(data, "session", return_value=client):
            first = json.loads(data.ga4_list_properties())
            data.ga4_list_properties(page_token=first["nextPageToken"])
        self.assertEqual(client.get.call_args.kwargs["params"], {"pageToken": "next"})
        with patch.object(analytics, "session", return_value=client), patch.object(
            sys, "argv", ["google_analytics", "properties", "--page-token", "more"]
        ), patch("builtins.print"):
            analytics.main()
        self.assertEqual(client.get.call_args.kwargs["params"], {"pageToken": "more"})
