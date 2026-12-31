from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from filelock import FileLock

from tooling import hooks, preflight, skills, sync
from tooling.__main__ import main
from tooling.manifest import detect_platform, venv_python


class Preflight(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.repo = self.root / "tooling"
        py = venv_python(self.repo)
        py.parent.mkdir(parents=True)
        py.touch()
        self.local = self.repo / "manifest.local.yaml"
        self.config = {"preflight": {"enabled": True}}
        skills.write(self.local, self.config)
        skills.write(self.repo / "manifest.yaml", {"mcp_servers": {}})
        self.cache = self.repo / ".preflight" / "state.yaml"
        self.guidance = self.home / ".codex/AGENTS.md"
        self.sync()

    def sync(self):
        with redirect_stdout(StringIO()):
            self.assertEqual(sync.run_sync(self.repo, home=self.home, apply=True), 0)

    def run_cli(self, *flags, status=0):
        args = ["preflight", "--repo-root", str(self.repo), "--home", str(self.home), "--quiet", *flags]
        with redirect_stdout(StringIO()) as output:
            result = main(args)
        self.assertEqual(result, status, output.getvalue())
        return output.getvalue()

    def test_policy_is_local_and_preview_does_not_write(self):
        self.local.unlink()
        skills.write(self.repo / "manifest.yaml", self.config)
        with patch.object(preflight, "run_doctor", return_value=0) as doctor:
            self.assertEqual(self.run_cli("--wait"), "")
            doctor.assert_called_once()
        skills.write(self.local, self.config)
        self.assertIn("current", self.run_cli("--preview"))
        self.assertFalse(self.cache.parent.exists())
        self.assertEqual(self.run_cli("--wait"), "")
        with patch.object(preflight, "start_worker") as launch:
            self.assertEqual(self.run_cli(), "")
            launch.assert_not_called()

    def test_update_only_unedited_blocks_and_preserve_file(self):
        self.guidance.write_text(self.guidance.read_text() + "personal section\n")
        prefs = self.root / "prefs.yaml"
        skills.write(prefs, {"shared": "Keep it short."})
        skills.write(self.local, dict(self.config, preferences_file=str(prefs)))
        self.assertIn("instructions", self.run_cli("--preview"))
        self.assertNotIn("Keep it short", self.guidance.read_text())
        self.assertEqual(self.run_cli("--wait"), "")
        text = self.guidance.read_text()
        self.assertTrue(text.endswith("personal section\n"))
        self.assertIn("Keep it short", text)
        self.assertTrue(list(self.guidance.parent.glob("AGENTS.md.bak-*")))
        self.assertEqual(self.run_cli(), "")
        self.guidance.write_text(text.replace("Keep it short", "manual edit"))
        self.assertIn("Review Codex", self.run_cli("--wait", status=1))
        self.assertIn("manual edit", self.guidance.read_text())

    def test_missing_mcp_is_never_installed(self):
        skills.write(self.repo / "manifest.yaml", {"mcp_servers": {"new": {"url": "https://example.org"}}})
        config = self.home / ".codex/config.toml"
        config.write_text("# untouched")
        self.assertIn("missing new", self.run_cli("--wait", status=1))
        self.assertEqual(config.read_text(), "# untouched")

    def test_hooks_preserve_existing_entries_and_fallback(self):
        path = self.home / ".codex/hooks.json"
        custom = {"hooks": [{"type": "command", "command": "echo other"}]}
        path.write_text(json.dumps({"hooks": {"SessionStart": [custom]}}))
        with redirect_stdout(StringIO()):
            for _ in range(2):
                hooks.run_hooks("install", self.repo, home=self.home, apply=True)
        groups = json.loads(path.read_text())["hooks"]["SessionStart"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0], custom)
        self.assertIn("preflight --quiet --hook codex", groups[1]["hooks"][0]["command"])
        self.sync()
        for name in (".codex/AGENTS.md", ".claude/CLAUDE.md"):
            self.assertNotIn("-m tooling", (self.home / name).read_text())
        self.assertIn("preflight --quiet", (self.home / ".gemini/GEMINI.md").read_text())
        with redirect_stdout(StringIO()):
            hooks.run_hooks("uninstall", self.repo, home=self.home, apply=True)
        self.assertEqual(json.loads(path.read_text())["hooks"]["SessionStart"], [custom])
        self.sync()
        self.assertIn("preflight --quiet", self.guidance.read_text())

    def test_concurrent_start_and_cached_worker(self):
        self.cache.parent.mkdir()
        with patch.object(preflight, "start_worker") as launch:
            with FileLock(self.cache.parent / "run.lock"):
                self.assertEqual(self.run_cli(), "")
            launch.assert_not_called()
            self.assertEqual(self.run_cli(), "")
            launch.assert_called_once()
        self.run_cli("--worker")
        before = self.cache.read_bytes()
        with patch.object(preflight, "maintenance") as work:
            self.run_cli("--worker")
            work.assert_not_called()
        self.assertEqual(before, self.cache.read_bytes())

    def registry(self):
        spec = {"github": "example/skills", "include": ["one"]}
        root = skills.base(self.home) / "demo"
        (root / "one").mkdir(parents=True)
        (root / "one/SKILL.md").write_text("old")
        pin = dict(github=spec["github"], revision="a"*40, hashes=skills.inventory(root))
        skills.write(root.with_suffix(".yaml"), pin)
        registry = self.root / "skills.yaml"
        skills.write(registry, {"demo": spec})
        skills.write(registry.with_suffix(".lock.yaml"), {"demo": pin})
        self.config["skill_registry"] = str(registry)
        skills.write(self.local, self.config)
        return root, pin

    def test_stale_report_runs_in_worker_and_review_only_once(self):
        root, pin = self.registry()
        report = root.parent / skills.REPORT
        skills.write(report, {"checked": "old"})
        os.utime(report, (1, 1))
        newer = dict(pin, revision="b"*40, hashes={"one": "c"*64})
        with patch.object(skills, "stage", return_value=(None, newer)) as stage:
            self.assertEqual(self.run_cli("--worker"), "")
            stage.assert_called_once()
            self.assertIn("Review with skills diff", self.run_cli(status=1))
            self.assertEqual(self.run_cli(), "")
            self.assertEqual(self.run_cli("--wait"), "")
            stage.assert_called_once()
        self.assertEqual(skills.inventory(root), pin["hashes"])
        self.assertEqual(skills.read(report)["pending"], ["demo"])

    def test_failed_fetch_backs_off_and_preserves_report(self):
        root, _ = self.registry()
        report = root.parent / skills.REPORT
        skills.write(report, {"checked": "old"})
        os.utime(report, (1, 1))
        with patch.object(skills, "stage", side_effect=OSError("sensitive")):
            self.assertEqual(self.run_cli("--worker", status=1), "")
            self.assertIn("Skill check failed", self.run_cli(status=1))
            self.assertNotIn("sensitive", self.cache.read_text())
            self.assertGreater(skills.read(self.cache)["delay"], preflight.FETCH_TTL_SECONDS)
        self.assertEqual(skills.read(report), {"checked": "old"})

    def test_shared_report_is_read_only(self):
        root, _ = self.registry()
        self.config["preflight"]["report"] = "shared"
        skills.write(self.local, self.config)
        with patch.object(skills, "run") as check:
            self.assertIn("shared skill report", self.run_cli("--wait", status=1))
            check.assert_not_called()
        self.assertFalse((root.parent / skills.REPORT).exists())

    def test_reviewed_install_rejects_wrong_hash_and_local_edits(self):
        root, pin = self.registry()
        skills.write(root.parent / skills.REPORT, {"checked": "today"})
        expected = self.root / "new"
        (expected / "one").mkdir(parents=True)
        (expected / "one/SKILL.md").write_text("new")
        new = dict(pin, revision="b"*40, hashes=skills.inventory(expected))
        self.assertEqual(self.run_cli("--wait"), "")
        skills.write(self.root / "skills.lock.yaml", {"demo": new})
        with patch.object(preflight, "start_worker") as launch:
            self.assertEqual(self.run_cli(), "")
            launch.assert_called_once()
        with patch.object(skills, "stage", return_value=(expected, pin)):
            self.assertIn("locked skills", self.run_cli("--wait", status=1))
        self.assertEqual(skills.inventory(root), pin["hashes"])
        with patch.object(skills, "stage", return_value=(expected, new)):
            result = json.loads(self.run_cli("--wait", "--hook", "claude"))
            self.assertTrue(result["hookSpecificOutput"]["reloadSkills"])
        self.assertEqual(skills.inventory(root), new["hashes"])
        self.assertEqual(self.run_cli(), "")
        (root / "one/SKILL.md").write_text("local")
        with patch.object(skills, "stage") as stage:
            self.assertIn("local edits", self.run_cli("--wait", status=1))
            stage.assert_not_called()
        self.assertEqual((root / "one/SKILL.md").read_text(), "local")

    def test_notify_once_and_keep_local_auth_warnings(self):
        self.config["preflight"]["notify"] = True
        skills.write(self.local, self.config)
        root, _ = self.registry()
        skills.write(root.parent / skills.REPORT, {"checked": "today"})
        self.assertEqual(self.run_cli("--wait"), "[agent-tooling] Tooling updated.\n")
        self.assertEqual(self.run_cli(), "")
        skills.write(self.repo / "manifest.yaml", {"mcp_servers": {
            "service": {"url": "https://example.org", "auth_check": "env:TEST_PREFLIGHT_MISSING"}}})
        result = json.loads(self.run_cli("--hook", "codex", status=1))
        self.assertIn("TEST_PREFLIGHT_MISSING", result["systemMessage"])

    def test_missing_link_repaired_foreign_link_preserved(self):
        root, _ = self.registry()
        skills.write(root.parent / skills.REPORT, {"checked": "today"})
        self.assertEqual(self.run_cli("--wait"), "")
        link = self.home / ".agents/skills/one"
        self.assertEqual(link.resolve(), root / "one")
        sync._unlink_dir_link(link, detect_platform())
        self.assertEqual(self.run_cli(), "")
        self.assertEqual(link.resolve(), root / "one")
        sync._unlink_dir_link(link, detect_platform())
        other = self.root / "foreign"
        other.mkdir()
        sync._make_dir_link(link, other, detect_platform())
        self.assertIn("conflicting", self.run_cli("--wait", status=1))
        self.assertEqual(link.resolve(), other)


class RepositoryUpdates(unittest.TestCase):
    def git(self, path, *args):
        return subprocess.run(["git", "-c", "user.email=test@example.com", "-c", "user.name=Fixture", *args],
                              cwd=path, check=True, text=True, capture_output=True).stdout.strip()

    def commit(self, path, name):
        (path / name).write_text("new")
        self.git(path, "add", name)
        self.git(path, "commit", "-m", name)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.upstream = self.root / "upstream"
        self.live = self.root / "live"
        self.upstream.mkdir()
        self.git(self.upstream, "init", "-b", "main")
        self.commit(self.upstream, "start")
        self.git(self.root, "clone", str(self.upstream), "live")
        self.origin = self.git(self.live, "remote", "get-url", "origin")
        self.commit(self.upstream, "next")

    def test_only_clean_tracked_main_fast_forwards(self):
        self.assertIn("review", preflight.fast_forward(self.live, "wrong"))
        self.git(self.live, "switch", "-c", "datamatt/development")
        self.assertIn("review", preflight.fast_forward(self.live, self.origin))
        self.git(self.live, "switch", "main")
        (self.live / "untracked").touch()
        self.assertIn("review", preflight.fast_forward(self.live, self.origin))
        (self.live / "untracked").unlink()
        self.assertFalse((self.live / "next").exists())
        self.assertEqual(preflight.fast_forward(self.live, self.origin), "updated")
        self.assertTrue((self.live / "next").exists())
        self.assertEqual(preflight.fast_forward(self.live, self.origin), "current")
        self.commit(self.upstream, "requirements.txt")
        self.assertIn("dependency", preflight.fast_forward(self.live, self.origin))
        self.assertFalse((self.live / "requirements.txt").exists())

    def test_divergence_does_not_merge(self):
        self.commit(self.live, "mine")
        self.assertIn("diverged", preflight.fast_forward(self.live, self.origin))
        self.assertFalse((self.live / "next").exists())

    def test_unpublished_settings_do_not_become_approved_inputs(self):
        path = self.live / "start"
        preflight.check_reviewed(path)
        path.write_text("unreviewed")
        with self.assertRaises(ValueError):
            preflight.check_reviewed(path)
