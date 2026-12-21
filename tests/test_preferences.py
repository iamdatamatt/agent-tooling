from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

from tooling.__main__ import main
from tooling.preferences import copy_text, preferences, render


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "home"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.file = self.root / "private.yaml"
        self.file.write_text("shared: private-example\nagents: agent-only\nskydive: voice-only\ncli: terminal-only\n")
        (self.repo / "manifest.yaml").write_text("mcp_servers: {}")
        (self.repo / "manifest.local.yaml").write_text(yaml.safe_dump({"preferences_file": str(self.file)}))
        python = self.repo / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.touch()

    def command(self, *args, status=0):
        out = StringIO()
        with redirect_stdout(out):
            rc = main(["--repo-root", str(self.repo), "--home", str(self.home), "--platform", "linux", *args])
        self.assertEqual(rc, status, out.getvalue())
        self.assertNotIn("private-example", out.getvalue())
        return out.getvalue()

    def test_private_sync(self):
        soul = self.home / ".hermes/profiles/demo/SOUL.md"
        soul.parent.mkdir(parents=True)
        soul.write_text("Keep this")
        self.command("sync")
        self.assertEqual(soul.read_text(), "Keep this")
        self.command("sync", "--apply")
        self.assertTrue(soul.read_text().startswith("Keep this"))
        self.assertIn("private-example", soul.read_text())
        self.assertNotIn("terminal-only", soul.read_text())
        self.assertEqual(soul.read_text().count("agent-only"), 1)
        for name in (".codex/AGENTS.md", ".claude/CLAUDE.md", ".gemini/GEMINI.md"):
            self.assertEqual((self.home / name).read_text().count("agent-only"), 1)
        codex = self.home / ".codex/AGENTS.md"
        self.assertIn("terminal-only", codex.read_text())
        self.assertNotIn("voice-only", codex.read_text())
        self.assertNotIn("PLAN", self.command("sync"))
        self.command("doctor", "--quiet")
        self.command("sync", "--apply")
        backups = list(self.home.rglob("preferences-*.yaml"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(yaml.safe_load(backups[0].read_text()), preferences(self.repo))
        codex.unlink()
        self.assertIn("instruction drift", self.command("doctor", "--quiet", status=1))
        self.file.unlink()
        self.command("sync", "--apply", status=1)
        self.assertFalse(codex.exists())

    def test_clipboard(self):
        prefs = preferences(self.repo)
        self.assertEqual(render(prefs, "claude-desktop"), "private-example")
        with patch("tooling.preferences.subprocess.run") as run:
            copy_text(render(prefs, "skydive"), "wsl")
            self.assertEqual(run.call_args.kwargs["input"], b"private-example\n\nvoice-only")
            self.assertNotIn("private-example", str(run.call_args.args))

    def test_corrupt_markers(self):
        codex = self.home / ".codex/AGENTS.md"
        codex.parent.mkdir(parents=True)
        codex.write_text("<!-- agent-tooling-sync:start -->")
        self.command("sync", "--apply", status=1)
        self.assertEqual(codex.read_text(), "<!-- agent-tooling-sync:start -->")

    def test_git_guidance_reaches_each_target_once(self):
        with self.file.open("a") as f:
            f.write("branch_prefix: team/\npull_request: |\n  Lead with the change.\n  Collapse logs.\n")
        prefs = preferences(self.repo)
        for target in ("shared", "cli", "agents", "claude-desktop", "skydive"):
            text = render(prefs, target)
            self.assertEqual(text.count("team/"), 1)
            self.assertEqual(text.count("Lead with the change.\nCollapse logs."), 1)
            self.assertEqual("agent-only" in text, target in ("cli", "agents"))
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(main(["instructions", "show", "shared", "--repo-root", str(self.repo)]), 0)
        self.assertEqual(output.getvalue().strip(), render(prefs, "shared"))
        self.command("sync", "--apply")
        self.command("doctor", "--quiet")
        self.file.write_text(self.file.read_text().replace("team/", "other/"))
        self.assertIn("instruction drift", self.command("doctor", "--quiet", status=1))

    def test_invalid_prefix_stops_sync(self):
        for prefix in ["team", "/team/", "team//", "team/../", "-bad/", "new\nrule/"]:
            with self.subTest(prefix=prefix):
                self.file.write_text(yaml.safe_dump(dict(shared="example", branch_prefix=prefix)))
                self.command("sync", "--apply", status=1)
                self.assertFalse((self.home / ".codex/AGENTS.md").exists())
