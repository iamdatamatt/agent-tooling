"""Exercise discovery with synthetic clients and no provider calls."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tooling.__main__ import main
from tooling.desktop import inventory
from tooling.live_mcps import check


class LiveMcpTests(unittest.TestCase):
    @patch("tooling.live_mcps.probe")
    def test_auth_record_does_not_prove_discovery(self, probe):
        probe.return_value = {"result": {"data": [
            {"name": "saved", "authStatus": "oAuth", "toolsError": "sensitive failure", "tools": {}},
            {"name": "local", "tools": {"demo": {}}},
            {"name": "signed_out", "authStatus": "notLoggedIn", "tools": {"cached": {}}},
            {"name": "empty", "tools": {}},
            {"name": "extra", "tools": {"plugin": {}}},
        ]}}
        failed, notes = check("codex", {"saved": "saved", "canonical": "local", "empty": "empty",
                                        "signed_out": "signed_out", "gone": "gone"}, Path.home())
        self.assertEqual(len(failed), 4)
        self.assertIn("1/5", notes[0])
        self.assertIn("extra", notes[1])
        self.assertNotIn("sensitive", str(failed + notes))
        self.assertIn("codex: signed_out authentication required", failed)
        probe.return_value["result"]["nextCursor"] = "more"
        with self.assertRaises(ValueError):
            check("codex", {"demo": "demo"}, Path.home())

    @patch("tooling.live_mcps.subprocess.run")
    def test_claude_unverified_and_errors_are_not_success(self, run):
        run.return_value.stdout = (
            "unexpected private text: message - unexpected output\n"
            "local: private command - ✔ Connected\n"
            "windows: private command - √ Connected\n"
            "remote: private URL - ! Needs authentication\n"
            "skipped: private command - Not checked (folder not trusted)\n"
            "unknown: private URL - unexpected output\n"
        )
        names = ("local", "windows", "remote", "skipped", "unknown")
        failed, notes = check("claude", dict(zip(names, names)), Path.home())
        self.assertEqual(len(failed), 3)
        self.assertIn("2/5", notes[0])
        self.assertNotIn("private", str(failed + notes))

    def test_mac_desktop_summary_only_includes_local_names(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "Library/Application Support/Claude/claude_desktop_config.json"
            config.parent.mkdir(parents=True)
            config.write_text('{"mcpServers":{"local":{"command":"private-command"}}}')
            result = inventory(Path(tmp), "mac")
            self.assertEqual(result["mcp_names"]["claude_desktop"], ["local"])
            self.assertNotIn("private-command", str(result))

    @patch("tooling.manifest.detect_platform", return_value="mac")
    def test_desktop_ui_limit_is_actionable(self, _platform):
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["desktop", "doctor", "--live"]), 1)
        self.assertIn("Windows or WSL", out.getvalue())
