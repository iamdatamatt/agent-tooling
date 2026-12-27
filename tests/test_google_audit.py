"""Offline Google request, routing and profile checks."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from servers import google_analytics as analytics
from servers import google_data_mcp as data
from servers import google_tokens, local_env
from servers import google_workspace_mcp as workspace
from tooling.doctor import _check_auth


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.session.return_value.post.return_value.json.return_value = {}
        for module in (analytics, data):
            self.enterContext(patch.object(module, "session", self.session))

    def cli(self, *args):
        with patch.object(sys, "argv", ["google_analytics", *args]), patch("builtins.print"):
            analytics.main()

    def test_property_validation_precedes_sign_in(self):
        for value in ("", "properties/123", "123?query", "１２３", " 123"):
            for command, tool in (("report", data.ga4_report), ("realtime", data.ga4_realtime)):
                with self.subTest(value=value, command=command):
                    with self.assertRaisesRegex(ValueError, "numeric"):
                        tool(value)
                    with self.assertRaisesRegex(ValueError, "numeric"):
                        self.cli(command, value)
        self.session.assert_not_called()

    def test_cli_and_mcp_report_urls_and_metrics(self):
        for command, tool, method, metric in (
            ("report", data.ga4_report, "runReport", "sessions"),
            ("realtime", data.ga4_realtime, "runRealtimeReport", "activeUsers"),
        ):
            post = self.session.return_value.post
            post.reset_mock()
            self.cli(command, "123")
            tool("123")
            self.cli(command, "123", "--metrics", "eventCount")
            self.assertEqual(post.call_count, 3)
            for call, expected in zip(post.call_args_list, (metric, metric, "eventCount")):
                self.assertEqual(call.args[0], f"https://analyticsdata.googleapis.com/v1beta/properties/123:{method}")
                self.assertEqual(call.kwargs["json"]["metrics"], [{"name": expected}])

    def test_filter_requires_an_object_before_sign_in(self):
        for value in ("null", "[]", "0", "true", '"text"'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "JSON object"):
                data.ga4_report("123", dimension_filter_json=value)
        self.session.assert_not_called()
        expression = {"notExpression": {"filter": {"fieldName": "city", "stringFilter": {"value": "example"}}}}
        data.ga4_report("123", dimension_filter_json=json.dumps(expression))
        self.assertEqual(self.session.return_value.post.call_args.kwargs["json"]["dimensionFilter"], expression)

    def test_search_console_midnight_in_standard_and_daylight_time(self):
        for instant, pacific_date, lagged in (
            ("2026-01-03T07:59:59+00:00", "2026-01-02", "2025-12-31"),
            ("2026-01-03T08:00:00+00:00", "2026-01-03", "2026-01-01"),
            ("2026-07-03T06:59:59+00:00", "2026-07-02", "2026-06-30"),
            ("2026-07-03T07:00:00+00:00", "2026-07-03", "2026-07-01"),
        ):
            with self.subTest(instant=instant), patch.object(analytics, "datetime") as clock:
                clock.now.side_effect = datetime.fromisoformat(instant).astimezone
                self.assertEqual(analytics.rolling_dates(1, gsc=True), (lagged, lagged))
                data.gsc_query("sc-domain:example.org", start_date="2025-12-01")
                body = self.session.return_value.post.call_args.kwargs["json"]
                self.assertEqual(body["endDate"], pacific_date)


def reply(status=200, **fields):
    return SimpleNamespace(status_code=status, text=json.dumps({"id": 1, **fields}), headers={})


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, GOOGLE_TOKEN_DIR=str(self.root),
                                     GOOGLE_ACCOUNTS="", GOOGLE_MCP_ENDPOINT="v1self"))
        self.post = self.enterContext(patch.object(workspace.requests, "post", return_value=reply(result={})))
        self.load = self.enterContext(patch.object(
            google_tokens.Credentials, "from_authorized_user_file",
            return_value=SimpleNamespace(expired=False, valid=True, token="fixture"),
        ))

    def account(self, name, base=None):
        folder = (base or self.root) / name
        folder.mkdir(parents=True)
        (folder / "google_token.json").write_text("{}", encoding="utf-8")

    def test_only_resource_errors_confirm_absence(self):
        self.account("a")
        self.account("b")
        missing = reply(result={"isError": True, "content": [{"text": "Requested entity was not found."}]})
        for failure in (
            reply(status=404),
            reply(error={"code": -32601, "message": "Method not found"}),
            reply(error={"code": 403, "message": "Permission denied for 404"}),
            reply(error={"code": 403, "message": "Resource not found"}),
            reply(result={"isError": True, "content": [{"text": "No such method"}]}),
            reply(result={"isError": True, "content": [{"text": "Access denied"}], "metadata": {"id": 404}}),
        ):
            with self.subTest(failure=failure):
                self.post.side_effect = [missing, failure]
                response = json.loads(workspace.workspace_call("gmail", "get_message"))
                self.assertIsNone(response["found"])
                self.assertEqual(response["status"], "incomplete")
                self.assertNotIn("Permission denied", json.dumps(response))
        self.post.side_effect = [missing, reply(error={"code": 404, "message": "Message not found"})]
        response = json.loads(workspace.workspace_call("gmail", "get_message"))
        self.assertIs(response["found"], False)
        self.assertEqual(response["status"], "not_found")

    def test_skip_bad_sibling_but_reject_bad_override(self):
        for name in ("valid", "all", "invalid,entry"):
            self.account(name)
        info = json.loads(workspace.workspace_accounts())
        self.assertEqual(info["accounts"], [{"account": "valid", "token_present": True}])
        self.assertIn("Skipped 2", info["warnings"][0])
        self.assertNotIn("invalid,entry", json.dumps(info))
        with self.assertLogs(workspace.__name__, "WARNING"):
            result = json.loads(workspace.workspace_call("gmail", "get_message", account="valid"))
        self.assertEqual(result["account"], "valid")
        with patch.dict(os.environ, GOOGLE_ACCOUNTS="valid,all"), self.assertRaises(ValueError):
            workspace.workspace_accounts()

    def test_settings_are_read_once_per_operation(self):
        first, second = self.root / "first", self.root / "second"
        for i in range(10):
            self.account(str(i), first)
        self.account("next", second)
        with patch.dict(os.environ, GOOGLE_TOKEN_DIR=""), patch.object(local_env, "load_env_file") as settings:
            settings.return_value = {"GOOGLE_TOKEN_DIR": str(first)}
            self.assertEqual(len(json.loads(workspace.workspace_accounts())["accounts"]), 10)
            settings.assert_called_once()
            results = json.loads(workspace.workspace_call("gmail", "list_messages"))["results"]
            self.assertEqual(settings.call_count, 2)
            self.assertEqual([r["account"] for r in results if r["ok"]], [str(i) for i in range(10)])
            self.assertEqual(self.load.call_count, 10)
            settings.return_value = {"GOOGLE_TOKEN_DIR": str(second)}
            self.assertEqual(json.loads(workspace.workspace_list_tools("gmail"))["account"], "next")
            self.assertEqual(settings.call_count, 3)
            self.assertEqual(self.load.call_args.args[0], str(second / "next/google_token.json"))

    def test_explicit_home_owns_tilde_settings(self):
        native, selected = self.root / "native", self.root / "selected"
        self.account("fixture", native / "accounts")
        (self.root / ".env").write_text("GOOGLE_TOKEN_DIR=~/accounts\n", encoding="utf-8")
        with patch.dict(os.environ, HOME=str(native), USERPROFILE=str(native), GOOGLE_TOKEN_DIR=""):
            self.assertIsNone(_check_auth("google_oauth", {}, native, self.root)[0])
            self.assertIsNotNone(_check_auth("google_oauth", {}, selected, self.root)[0])
            with patch.dict(os.environ, GOOGLE_TOKEN_DIR="~"):
                self.assertEqual(local_env.token_base_dir(self.root, selected), selected)
