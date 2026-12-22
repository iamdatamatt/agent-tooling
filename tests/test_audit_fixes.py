"""Regression tests for the December 2026 audit fixes."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from servers.google_tokens import validate_account
from servers.local_env import is_reserved_name
from tooling import hooks, parity, skills, sync
from tooling.__main__ import main
from tooling.manifest import REPO_ROOT, resolve_mcps

TOOLS = {name: shutil.which(name) for name in ("bash", "dirname")}  # Found before setUp patches which.
HTTP = {"url": "https://example.org/mcp"}


class AuditFixes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "home"
        self.paths = sync.harness_paths(self.home, "linux")
        self.enterContext(patch("tooling.sync.shutil.which", return_value=None))
        self.manifest({"demo": HTTP})

    def manifest(self, servers, **extra):
        (self.root / "manifest.yaml").write_text(yaml.safe_dump({"mcp_servers": servers, **extra}), encoding="utf-8")

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def cli(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            status = main(["--repo-root", str(self.root), "--home", str(self.home), "--platform", "linux", *args])
        return status, output.getvalue()

    def test_reserved_windows_names(self):
        for name in ("con", "NUL.txt", "com1", "LPT\u00b9", "aux .md", "CONIN$"):
            self.assertTrue(is_reserved_name(name), name)
        for name in ("console", "com0", "com10", "work", "my.con", ""):
            self.assertFalse(is_reserved_name(name), name)
        self.assertEqual(validate_account("work"), "work")
        with self.assertRaises(ValueError):
            validate_account("com1")
        self.assertFalse(skills.valid_name("nul"))

    def test_partial_sync_remembers_what_it_created(self):
        codex = self.write(self.paths["codex"], '[mcp_servers.demo]\nurl = "https://example.org/old"\nhttp_headers = {X = "y"}\n')
        status, output = self.cli("sync", "--apply")
        self.assertEqual(status, 1)
        self.assertIn("[Claude] ADD    demo", output)
        codex.write_text("", encoding="utf-8")
        self.manifest({})
        self.assertEqual(self.cli("sync", "--apply", "--prune")[0], 0)
        self.assertEqual(json.loads(self.paths["claude"].read_text(encoding="utf-8"))["mcpServers"], {})

    def test_failed_update_keeps_ownership_of_the_old_entry(self):
        self.assertEqual(self.cli("sync", "--apply")[0], 0)
        self.manifest({"demo": {"url": "https://example.org/new"}})
        with patch("tooling.sync.replace_file", side_effect=ValueError("changed")):
            self.assertEqual(self.cli("sync", "--apply")[0], 1)
        self.manifest({})
        self.cli("sync", "--apply", "--prune")
        self.assertEqual(json.loads(self.paths["claude"].read_text(encoding="utf-8"))["mcpServers"], {})

    def test_failed_client_command_is_reported_without_arguments(self):
        error = subprocess.CalledProcessError(1, ["hermes", "private-value"])
        with patch("tooling.sync.sync_mcp_file", side_effect=error):
            status, output = self.cli("sync", "--apply")
        self.assertEqual(status, 1)
        self.assertIn("Sync stopped.", output)
        self.assertNotIn("private-value", output)

    def test_replace_file_refuses_a_concurrent_change(self):
        path = self.write(self.root / "settings.json", "{}")
        original, _ = sync.read_file(path)
        path.write_text('{"saved": true}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "changed while"):
            sync.replace_file(path, original, "{}")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"saved": True})
        with self.assertRaises(FileExistsError):
            sync.replace_file(path, None, "{}")
        self.assertFalse(list(self.root.glob("tmp*")))

    @unittest.skipIf(os.name == "nt", "POSIX links and modes")
    def test_replace_file_keeps_links_and_modes(self):
        real = self.write(self.root / "dotfiles/settings.json", "{}")
        real.chmod(0o640)
        link = self.root / "settings.json"
        link.symlink_to(real)
        sync.replace_file(link, b"{}", "[]")
        self.assertTrue(link.is_symlink())
        self.assertEqual(real.read_text(encoding="utf-8"), "[]")
        self.assertEqual(real.stat().st_mode & 0o777, 0o640)

    def test_backups_are_limited_to_our_own_format(self):
        path = self.write(self.root / "config.toml", "x")
        for day in range(1, 9):
            self.write(self.root / f"config.toml.bak-2026010{day}-000000-abcd_123", "old")
        kept = [self.write(self.root / name, "keep") for name in ("config.toml.bak-manual", "other.toml.bak-20260101-000000-abcd_123",
            "config.toml.bak-20200101-000000-before-migration")]
        newest = sync.backup_file(path)
        backups = sorted(p for p in self.root.glob("config.toml.bak-2*") if p not in kept)
        self.assertEqual(len(backups), sync.KEEP_BACKUPS)
        self.assertEqual([p.name[16:24] for p in backups[:-1]], ["20260105", "20260106", "20260107", "20260108"])
        self.assertIn(newest, backups)
        self.assertTrue(all(p.exists() for p in kept))

    def test_guidance_does_not_depend_on_path(self):
        manifest = {"instructions": {"clis": [{"name": "gh", "label": "GitHub CLI", "note": "Ask first."}]}}
        with patch("tooling.sync.shutil.which", return_value="/bin/gh"):
            found = sync.build_instructions_block(manifest, self.root, "linux")
        self.assertEqual(found, sync.build_instructions_block(manifest, self.root, "linux"))
        self.assertIn("- `gh` (GitHub CLI): Ask first.", found)

    def test_preview_works_without_a_codex_config(self):
        policy = self.write(self.root / "defaults.yaml", "parity: {retired_codex: [old@market]}\n")
        self.manifest({"demo": HTTP}, parity_file=str(policy))
        status, output = self.cli("sync")
        self.assertEqual(status, 0, output)
        self.assertIn("[Codex] ADD    demo", output)
        self.assertFalse(self.paths["codex"].exists())
        self.assertEqual(parity.issues(self.home, self.paths, {"retired_codex": ["old@market"]}, {}), [])

    def test_unsupported_manifest_settings_are_named(self):
        self.manifest({"demo": {"command": "reader", "env": {"KEY": "private-value"}}})
        for command in ("sync", "doctor"):
            status, output = self.cli(command)
            self.assertEqual(status, 1)
            self.assertIn("demo: env", output)
            self.assertNotIn("private-value", output)
        self.assertIn("demo", resolve_mcps({"mcp_servers": {"demo": {"command": "x", "runtime": "python"}}}))

    def test_hooks_follow_the_configured_claude_directory(self):
        other = self.root / "other"
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(other)), patch.object(Path, "home", return_value=self.home):
            with redirect_stdout(StringIO()):
                hooks.run_hooks("install", self.root, "linux", apply=True)
                self.assertTrue((other / "settings.json").exists())
                self.assertFalse((self.home / ".claude").exists())
                hooks.run_hooks("install", self.root, "linux", self.home, apply=True)
        self.assertTrue((self.home / ".claude/settings.json").exists())

    def test_a_moved_skill_source_can_be_updated(self):
        path = self.root / "skills.yaml"
        other = {"github": "test/other", "revision": "b" * 40, "hashes": {"two": "c" * 64}}
        skills.write(path, {"demo": {"github": "new/repo", "include": ["one"]}, "other": {"github": "test/other", "include": ["two"]}})
        skills.write(path.with_suffix(".lock.yaml"), {
            "demo": {"github": "old/repo", "revision": "a" * 40, "hashes": {"one": "d" * 64}}, "other": other})
        manifest = {"skill_registry": str(path)}
        with self.assertRaisesRegex(ValueError, "Run skills update demo"):
            skills.registry(manifest)
        # Updating another source must neither fail nor drop this entry from the lock file.
        self.assertEqual(skills.registry(manifest, updating=True, source="other")[1].keys(), {"demo", "other"})
        for source in ("demo", None):
            self.assertEqual(skills.registry(manifest, updating=True, source=source)[1], {"other": other})

    @unittest.skipIf(os.name == "nt", "POSIX bootstrap")
    def test_bootstrap_finds_a_versioned_python(self):
        tools = self.root / "bin"
        self.write(tools / "python3", "#!/bin/sh\nexit 1\n").chmod(0o755)
        self.write(tools / "python3.12", '#!/bin/sh\n[ "$1" = -c ] || echo "started $*"\n').chmod(0o755)
        for name in ("bash", "dirname"):
            (tools / name).symlink_to(TOOLS[name])
        result = subprocess.run([str(tools / "bash"), str(REPO_ROOT / "bootstrap.sh")], env={"PATH": str(tools)},
                                capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout), (0, "started -m tooling bootstrap\n"), result.stderr)


if __name__ == "__main__":
    unittest.main()
