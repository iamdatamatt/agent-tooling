"""Synthetic user grants, OAuth callbacks and Slack MCP responses."""
import asyncio
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx2
import requests
import yaml

from servers import slack_credentials as credentials, slack_mcp as bridge
from tooling import slack
from tooling.doctor import _check_auth, _smoke_test_stdio
from tooling.sync import harness_paths, run_sync

ROOT = Path(__file__).resolve().parents[1]
APP = {"client_id": "fixture", "client_secret": "dummy"}
GRANT = dict(client_id="fixture", team="T1", user="U1", access_token="synthetic",
             scopes=sorted(credentials.PUBLIC))


class SlackTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(tmp)
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.path = credentials.token_path()

    def test_callback_checks_state_and_scope(self):
        replies = []

        def launch(url):
            params = parse_qs(urlsplit(url).query)
            self.assertEqual(set(params["scope"][0].split()), credentials.PUBLIC)
            self.assertEqual(params["code_challenge_method"], ["S256"])
            self.assertNotIn("client_secret", params)

            def callback():
                with requests.Session() as client:
                    client.trust_env = False
                    for state in ("wrong", params["state"][0]):
                        response = client.get(params["redirect_uri"][0],
                                              params=dict(code="sample", state=state), timeout=3)
                        replies.append(response.status_code)

            self.thread = threading.Thread(target=callback)
            self.thread.start()
            return True

        with patch.object(slack.webbrowser, "open", side_effect=launch):
            code, redirect = slack.authorize("fixture", credentials.PUBLIC, "v" * 64)
        self.thread.join(5)
        self.assertEqual(replies, [400, 200])
        self.assertTrue(redirect.startswith("http://127.0.0.1:"))
        self.assertEqual(code, "sample")

    def test_grant_rejects_extra_permissions(self):
        with patch.object(requests, "post") as post:
            post.return_value.status_code = 200
            data = dict(ok=True, access_token="synthetic", user_id="U1",
                        team={"id": "T1"}, scope="search:read.public,channels:history")
            post.return_value.json.return_value = data
            self.assertEqual(credentials.exchange(APP, credentials.PUBLIC), GRANT)
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
            data["scope"] += ",chat:write"
            with self.assertRaises(ValueError):
                credentials.exchange(APP, credentials.PUBLIC)

    def test_private_login_saves_only_after_confirmation(self):
        private = credentials.PUBLIC | credentials.PRIVATE
        grant = dict(GRANT, scopes=sorted(private))
        with (redirect_stdout(StringIO()) as out, patch("sys.stdin.isatty", return_value=True),
              patch.object(out, "isatty", return_value=True),
              patch("builtins.input", side_effect=["fixture", "n", "fixture", "y"]),
              patch.object(slack.getpass, "getpass", return_value="dummy"),
              patch.object(slack, "authorize", return_value=("code", "url")) as auth,
              patch.object(slack, "exchange", return_value=grant)):
            self.assertEqual(slack.run_auth_slack(private=True), 1)
            self.assertFalse(self.path.exists())
            self.assertEqual(slack.run_auth_slack(private=True), 0)
            self.assertEqual(auth.call_args.args[1], private)
        self.assertNotIn("synthetic", out.getvalue())
        self.assertEqual(credentials.read_grant(), grant)

    def test_no_silent_workspace_change(self):
        with credentials.lock(self.path):
            credentials.save(self.path, GRANT)
        with (patch("sys.stdin.isatty", return_value=True),
              patch("builtins.input", side_effect=["fixture", "y"]),
              patch.object(slack.getpass, "getpass", return_value="dummy"),
              patch.object(slack, "authorize", return_value=("code", "url")),
              patch.object(slack, "exchange", return_value=dict(GRANT, team="T2")),
              redirect_stdout(StringIO()) as out):
            with patch("sys.stdout.isatty", return_value=True):
                self.assertEqual(slack.run_auth_slack(), 1)
        self.assertNotIn("synthetic", out.getvalue())
        self.assertEqual(credentials.read_grant(), GRANT)

    def test_doctor_and_rotation(self):
        self.assertTrue(_check_auth("slack_oauth", {}, self.home)[0])
        with credentials.lock(self.path):
            credentials.save(self.path, dict(GRANT, expires=1, client_secret="dummy", refresh_token="old"))
        with patch.object(credentials, "exchange", return_value=GRANT) as exchange:
            self.assertEqual(credentials.read_grant(), GRANT)
            self.assertEqual(credentials.read_grant(), GRANT)
            exchange.assert_called_once()
        self.assertIsNone(_check_auth("slack_oauth", {}, self.home)[0])
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_read_boundary(self):
        with patch.object(bridge, "read_grant") as read:
            for name in ("slack_send_message", "slack_update_message", "slack_read_thread/../write"):
                self.assertIn("Only allowlisted", asyncio.run(bridge.slack_read(name, {})))
            read.assert_not_called()
            read.side_effect = ValueError("private error")
            self.assertNotIn("private error", asyncio.run(bridge.slack_tools()))

    def test_streamable_http_search_thread_and_link(self):
        # Exercise the actual MCP client against a synthetic JSON-RPC transport.
        calls = []
        client_class = httpx2.AsyncClient

        def respond(request):
            self.assertEqual(str(request.url), bridge.ENDPOINT)
            self.assertEqual(request.headers["authorization"], "Bearer synthetic")
            msg = json.loads(request.content)
            if "id" not in msg:
                return httpx2.Response(202)
            if msg["method"] == "initialize":
                result = dict(protocolVersion=msg["params"]["protocolVersion"], capabilities={"tools": {}},
                              serverInfo={"name": "example", "version": "1"})
            elif msg["method"] == "tools/list":
                result = {"tools": [{"name": t, "inputSchema": {"type": "object"}}
                                    for t in ["slack_search_public", "slack_read_thread", "slack_send_message"]]}
            else:
                calls.append(msg["params"]["name"])
                result = {"content": [{"type": "text", "text": "sample alert"}]}
            return httpx2.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": result})

        def client(**kw):
            self.assertFalse(kw["follow_redirects"])
            return client_class(transport=httpx2.MockTransport(respond), **kw)

        with (patch.object(bridge, "read_grant", return_value=GRANT),
              patch.object(bridge.httpx2, "AsyncClient", side_effect=client),
              patch.object(requests, "get") as get):
            catalog = json.loads(asyncio.run(bridge.slack_tools()))
            self.assertEqual(set(catalog["tools"]), {"slack_search_public", "slack_read_thread"})
            for tool in catalog["tools"]:
                self.assertIn("sample alert", asyncio.run(bridge.slack_read(tool, {})))
            self.assertEqual(calls, list(catalog["tools"]))
            get.return_value.status_code = 200
            get.return_value.json.return_value = dict(ok=True, permalink="https://example.invalid/link")
            self.assertEqual(bridge.slack_permalink("C1", "1.0"), "https://example.invalid/link")
            self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_stdio_and_sync(self):
        self.assertEqual(asyncio.run(_smoke_test_stdio(
            sys.executable, [str(ROOT / "servers/slack_mcp.py")])), (True, "3 tools"))
        manifest = yaml.safe_load((ROOT / "manifest.yaml").read_text(encoding="utf-8"))
        repo = self.home / "repo"
        repo.mkdir()
        server = manifest["mcp_servers"]["slack_workspace"]
        (repo / "manifest.yaml").write_text(yaml.safe_dump(
            {"mcp_servers": {"slack_workspace": server}}), encoding="utf-8")
        with redirect_stdout(StringIO()):
            for platform in ("mac", "win", "wsl"):
                home = self.home / platform
                home.mkdir()
                paths = harness_paths(home, platform)
                paths["hermes"].parent.mkdir(parents=True)
                paths["hermes"].write_text("{}\n", encoding="utf-8")
                before = None
                for _ in range(2):
                    run_sync(repo_root=repo, plat=platform, home=home, apply=True, skip_instructions=True)
                    configs = [path.read_text(encoding="utf-8") for path in paths.values()]
                    if before:
                        self.assertEqual(configs, before)
                    before = configs
                for config in configs:
                    self.assertEqual(config.count("slack_workspace"), 1)
                    self.assertIn("slack_mcp.py", config)
                    self.assertNotIn("token", config)
