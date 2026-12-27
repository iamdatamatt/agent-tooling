import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import patch

import yaml

from tooling.__main__ import main
from tooling.desktop import compare, live_script, write_defaults
from tooling.schema_inventory import describe, hermes_options


class DesktopTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "profile"
        self.codex = self.home / ".codex/config.toml"
        self.claude = self.home / ".claude/settings.json"
        self.agy = self.home / ".gemini/antigravity-cli/settings.json"
        for file in (self.codex, self.claude, self.agy):
            file.parent.mkdir(parents=True)
        self.codex.write_text('# user comment\nmodel="example"\n[mcp_servers.demo]\ncommand="private-command"\n')
        self.claude.write_text('{"permissions":{"deny":["existing-rule"]},"env":{"TOKEN":"private-token"}}')
        self.agy.write_text('{"trustedWorkspaces":["private-path"]}')

    def cli(self, *args):
        return main(["--home", str(self.home), "--repo-root", str(self.root), "desktop", *args])

    def test_opt_out_filters_skills_and_live_clients(self):
        from tooling.manifest import load_manifest, resolve_skill_sources
        from tooling.parity import policy

        config = self.root / "manifest.yaml"
        config.write_text("disabled_clients: [typo]")
        with self.assertRaisesRegex(ValueError, "disabled_clients"):
            load_manifest(self.root)
        parity = self.root / "parity.yaml"
        parity.write_text("parity: {clients: [codex, claude, agy], windows_clients: [hermes, hermes/review]}")
        manifest = dict(disabled_clients=["agy", "hermes"], parity_file=str(parity),
                        skill_sources={"local": {"path": "source"}})
        self.assertEqual(policy(manifest)["clients"], ["codex", "claude"])
        self.assertEqual(policy(manifest)["windows_clients"], [])
        source = resolve_skill_sources(manifest, self.home, "win")["local"]
        self.assertFalse(source["hermes_external_dir"])
        self.assertFalse(any(".gemini" in p.parts for p in source["targets"]))

    def test_opt_out(self):
        (self.root / "manifest.yaml").write_text("mcp_servers: {demo: {url: 'https://example.org'}}")
        (self.root / "manifest.local.yaml").write_text("disabled_clients: [agy, hermes]\n")
        hermes = self.home / ".hermes/config.yaml"
        hermes.parent.mkdir()
        hermes.write_text("approvals: {mode: manual}\n")
        originals = {p: p.read_bytes() for p in (hermes, self.agy)}
        args = ["--home", str(self.home), "--repo-root", str(self.root)]
        self.assertEqual(main([*args, "sync", "--apply"]), 0)
        self.assertEqual(self.cli("sync", "--full-access", "--apply"), 0)
        self.assertEqual(self.cli("doctor", "--full-access"), 0)
        self.assertFalse((self.home / ".gemini/GEMINI.md").exists())
        self.assertFalse((self.home / ".gemini/config/mcp_config.json").exists())
        self.assertTrue((self.home / ".claude/CLAUDE.md").exists())
        for path, raw in originals.items():
            self.assertEqual(path.read_bytes(), raw)

    def test_explicit_access_idempotent(self):
        original = self.codex.read_bytes()
        self.assertEqual(self.cli("sync", "--full-access"), 0)
        self.assertEqual(self.codex.read_bytes(), original)
        with self.assertRaises(SystemExit):
            self.cli("sync", "--apply")
        self.assertEqual(self.cli("doctor", "--full-access"), 1)
        self.assertEqual(self.cli("sync", "--full-access", "--apply"), 0)
        self.assertEqual(self.cli("doctor", "--full-access"), 0)
        self.assertEqual(tomllib.loads(self.codex.read_text())["approval_policy"], "never")
        self.assertIn("# user comment", self.codex.read_text())
        self.assertEqual(json.loads(self.claude.read_text())["permissions"],
                         {"deny": ["existing-rule"], "defaultMode": "bypassPermissions"})
        self.assertEqual(json.loads(self.agy.read_text())["trustedWorkspaces"], ["private-path"])
        self.cli("sync", "--full-access", "--apply")
        self.assertEqual(len(list(self.home.rglob("*.bak-*"))), 3)

    def test_inventory_excludes_unrelated_content(self):
        with patch("tooling.desktop.run_live") as ps, patch("requests.get") as web:
            self.assertEqual(self.cli("backup"), 0)
            ps.assert_not_called()
            web.assert_not_called()
        out = next(self.home.rglob("desktop-*.yaml")).read_text(encoding="utf-8")
        self.assertNotIn("private-", out)
        self.assertEqual(yaml.safe_load(out)["mcp_names"]["codex"], ["demo"])

    def test_compare_local_and_desktop_settings(self):
        old = {"preferences": {"shared": "private"}, "settings": {"claude": {"theme": "auto"}},
               "mcp_names": {"claude": ["foo"]}, "desktop": {"app": {"panels": {"General": {"flag": True}}}}}
        new = {"preferences": {}, "settings": {"claude": {"theme": "dark"}},
               "mcp_names": {"claude": ["foo", "bar"]}, "desktop": {"app": {"panels": {"General": {"flag": False}}}}}
        diff = compare(old, new)
        self.assertFalse(diff["same_preferences"])
        self.assertEqual(diff["settings"]["claude"]["theme"], ["auto", "dark"])
        self.assertEqual(diff["mcp_names"]["claude"]["current_only"], ["bar"])
        self.assertEqual(diff["desktop"]["app"]["General"], ["flag"])
        self.assertNotIn("private", str(diff))

    def test_compare_reports_permission_guidance_and_missing_observations(self):
        before = {"settings": {}, "mcp_names": {}, "antigravity_desktop_preset": "one",
                  "desktop": {"Claude": {"status": "inspected", "guidance_matches": True,
                                         "panels": {"General": {"item": True}}}, "Other": {}}}
        after = {"settings": {}, "mcp_names": {}, "antigravity_desktop_preset": "two",
                 "desktop": {"Claude": {"status": "inspected", "guidance_matches": False,
                                        "guidance": "private", "panels": {"General": None}}}}
        result = compare(before, after)
        self.assertEqual(set(result["changed"]), {"antigravity_desktop_preset", "Claude.guidance_matches"})
        self.assertEqual(result["availability"], {"Claude.General": "only in previous", "Other": "only in previous"})
        self.assertNotIn("private", str(result))
        after["desktop"]["Claude"] = {"status": "open Settings to inspect"}
        result = compare(before, after)
        self.assertIn("Claude.status", result["changed"])
        self.assertEqual(result["availability"]["Claude.guidance_matches"], "only in previous")

    def test_skill_checker_only_requests_enabled_clients(self):
        from argparse import Namespace
        from tooling.desktop import run_desktop

        args = Namespace(action="doctor", home=self.home, platform="win", repo_root=self.root,
                         full_access=False, apply=False, live_skills=True, live=False)
        skill = self.root / "source/example"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").touch()
        for disabled, clients in [([], ["chatgpt", "agy"]), (["agy"], ["chatgpt"])]:
            (self.root / "manifest.yaml").write_text(yaml.safe_dump({
                "disabled_clients": disabled, "skill_sources": {"example": {"path": str(skill.parent)}}}))
            with patch("tooling.desktop.run_live") as live:
                live.return_value.returncode = 0
                self.assertEqual(run_desktop(args), 0)
                live.assert_called_once_with(self.root, "check-skills.ps1", {"skills": ["example"], "clients": clients})

    def test_no_concurrent_overwrite(self):
        original = self.claude.read_bytes()
        self.claude.write_text("{}")
        with self.assertRaises(ValueError):
            write_defaults(self.claude, original, {"permissions.defaultMode": "bypassPermissions"})
        self.assertEqual(self.claude.read_text(), "{}")

    @patch("tooling.desktop.detect_platform", return_value="wsl")
    def test_mismatched_windows_helper(self, _platform):
        (self.root / "tooling").mkdir()
        (self.root / "tooling/check-desktop.ps1").write_text("different")
        with patch.dict("os.environ", AGENT_TOOLING_WINDOWS_ROOT=str(self.root)):
            with self.assertRaises(ValueError):
                live_script("check-desktop.ps1", self.root)

    def test_schema_references_and_cycle(self):
        root = {"definitions": {"mode": {"enum": ["one", "two"]},
                                "loop": {"$ref": "#/definitions/loop"}}}
        self.assertEqual(describe(root, {"$ref": "#/definitions/mode"})["enum"], ["one", "two"])
        self.assertEqual(describe(root, {"$ref": "#/definitions/loop"}), {})

    def test_hermes_no_execution_or_rewrite(self):
        hermes = self.home / ".hermes/config.yaml"
        source = hermes.parent / "hermes-agent/hermes_cli/config_defaults.py"
        source.parent.mkdir(parents=True)
        source.write_text("raise RuntimeError()\nDEFAULT_CONFIG: dict = {'approvals': build()}\n")
        hermes.write_text("approvals:\n  mode: manual\n")
        self.assertTrue(hermes_options(hermes)["options"]["approvals"]["configured"])
        original = hermes.read_bytes()
        for flags in ((), ("--apply",)):
            with self.subTest(flags=flags):
                result = self.cli("sync", "--full-access", "--platform", "linux", *flags)
                self.assertEqual(result, 1)
                self.assertEqual(hermes.read_bytes(), original)
