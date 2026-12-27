import json
import os
import sys
import time
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from tooling import parity, skills
from tooling.sync import harness_paths


class Parity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.paths = harness_paths(self.home, "linux")
        self.path = self.paths["codex"]
        self.path.parent.mkdir()
        self.path.write_text('[plugins."old@market"]\nenabled = true\n', encoding="utf-8")
        self.cfg = dict(retired_codex=["old@market"], retired_claude=["sample@market"],
                        prefer_local=["app@market"], clients=["codex"])
        self.source = self.home / "source"
        self.sources = {"test": dict(path=self.source, locked=True)}
        self.skill(self.source, "shared")

    def skill(self, root, name):
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("example", encoding="utf-8")

    def test_target_only_matching_plugin_skill(self):
        folder = self.path.parent / "plugins/cache/market/app/v1/skills"
        self.skill(folder, "shared")
        self.skill(folder, "unique")
        args = self.home, self.paths, self.cfg, self.sources
        raw = self.path.read_text()
        self.assertEqual(len(parity.plugin_rules(*args)), 2)
        self.assertEqual(self.path.read_text(), raw)
        parity.plugin_rules(*args, apply=True)
        self.assertEqual(parity.plugin_rules(*args), [])
        doc = tomllib.loads(self.path.read_text())
        self.assertFalse(doc["plugins"]["old@market"]["enabled"])
        self.assertEqual(doc["skills"]["config"], [{"path": str(folder / "shared/SKILL.md"), "enabled": False}])
        self.skill(self.path.parent / "plugins/cache/market/app/v2/skills", "shared")
        self.assertEqual(len(parity.plugin_rules(*args)), 1)

    def test_preference_does_not_hide_an_unlocked_duplicate(self):
        self.path.write_text('[plugins."app@market"]\nenabled = true\n')
        self.skill(self.path.parent / "plugins/cache/market/app/v1/skills", "shared")
        self.sources["test"]["locked"] = False
        args = self.home, self.paths, self.cfg, self.sources
        self.assertEqual(parity.issues(*args), ["Codex enabled plugin app@market has cached overlap: shared"])
        self.sources["test"]["locked"] = True
        parity.plugin_rules(*args, apply=True)
        self.assertEqual(parity.issues(*args), [])

    @unittest.skipIf(os.name == "nt", "POSIX process groups")
    def test_probe_enforces_deadline_with_stuck_or_orphaned_pipe(self):
        stubborn = "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(8)"
        for program in [stubborn, f"import subprocess,sys; subprocess.Popen([sys.executable,'-c',{stubborn!r}])"]:
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                parity.probe([sys.executable, "-c", program], [({}, lambda r: True)], self.home, timeout=0.5)
            self.assertLess(time.monotonic() - start, 4)

    def test_probe_returns_a_matching_response(self):
        code = "import sys; input(); print('{}',flush=True); input(); print('{\"ok\":1}',flush=True)"
        result = parity.probe([sys.executable, "-c", code], [({}, lambda r: True), ({}, lambda r: r.get("ok"))],
                              self.home, timeout=5)
        self.assertEqual(result, {"ok": 1})

    @unittest.skipIf(os.name == "nt", "POSIX process groups")
    def test_probe_reaps_exited_client_when_group_is_already_gone(self):
        command = [sys.executable, "-c", "input(); print('{}', flush=True)"]
        with patch("tooling.parity.os.killpg", side_effect=PermissionError) as signal_group:
            reply = parity.probe(command, [({}, lambda r: True)], self.home, timeout=5)
        self.assertEqual(reply, {})
        self.assertEqual(signal_group.call_count, 1)

    def test_reactivation_and_shadowing(self):
        path = self.home / ".claude/settings.json"
        path.parent.mkdir()
        path.write_text(json.dumps(dict(enabledPlugins={"sample@market": True})))
        self.skill(self.home / ".gemini/config/skills", "shared")
        issues = parity.issues(self.home, self.paths, self.cfg, self.sources)
        self.assertEqual(len(issues), 3)

    def test_live_flags_missing_duplicate_and_unavailable(self):
        for response, expected in [
            (["shared"], []),
            ([], ["codex: missing shared"]),
            (["shared", "plugin:shared"], ["codex: duplicate commands shared"]),
            (OSError("offline"), ["codex: discovery unavailable (OSError)"]),
        ]:
            with self.subTest(response=response), patch.object(parity, "discover", side_effect=[response]):
                self.assertEqual(parity.check_live(self.cfg, self.sources, self.home), expected)

    def test_nested_source_validation(self):
        spec = self.home / "skills.yaml"
        for directory in ["../skills", "/skills", "plugins/../skills", "plugins/x:bad/skills"]:
            skills.write(spec, {"demo": dict(github="vendor/repo", directory=directory, include=["*"])})
            with self.assertRaises(ValueError):
                skills.registry({"skill_registry": str(spec)}, updating=True)

    def test_antigravity_explicit_directories_preserve_other_sources(self):
        file = self.home / ".gemini/config/skills.json"
        file.parent.mkdir(parents=True)
        file.write_text('{"entries": [{"path": "other"}], "exclude": ["old"]}')
        before = file.read_bytes()
        self.assertTrue(parity.agy_manifest(self.home, self.sources))
        self.assertEqual(file.read_bytes(), before)
        parity.agy_manifest(self.home, self.sources, apply=True)
        data = json.loads(file.read_text())
        self.assertEqual(data["exclude"], ["old"])
        self.assertEqual(data["entries"][0], {"path": "other"})
        self.assertEqual(data["entries"][1]["include_only"], ["shared"])
        self.assertFalse(parity.agy_manifest(self.home, self.sources))
        self.skill(self.source, "new-skill")
        self.assertTrue(parity.agy_manifest(self.home, self.sources))

    def test_retired_profile_alias(self):
        self.cfg["retired_hermes_prefixes"] = ["vendor-"]
        self.skill(self.paths["hermes"].parent / "profiles/research/skills/topic", "vendor-shared")
        issues = parity.issues(self.home, self.paths, self.cfg, self.sources)
        self.assertTrue(any("vendor-" in issue for issue in issues))

    def test_enabled_plugin_has_unreviewed_overlap(self):
        self.skill(self.path.parent / "plugins/cache/market/old/v1/skills", "shared")
        self.cfg["retired_codex"] = []
        problems = parity.issues(self.home, self.paths, self.cfg, self.sources)
        self.assertTrue(any("cached overlap" in issue for issue in problems))
