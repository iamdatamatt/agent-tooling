from concurrent.futures import ThreadPoolExecutor
import io
import threading
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from tooling import skills
from tooling.__main__ import main
from tooling.manifest import resolve_skill_sources
from tooling.sync import skill_profiles, sync_skill_sources


def snapshot(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo("skills/" + name)
            if content is None:
                info.type = tarfile.SYMTYPE
                info.linkname = "../../outside"
                tar.addfile(info)
            else:
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


class LockedSkills(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        path = self.home / "skills.yaml"
        self.spec = {"github": "test/skills", "include": ["one"]}
        self.manifest = {"skill_registry": str(path)}
        skills.write(path, {"demo": self.spec})
        skills.write(self.home / "manifest.yaml", self.manifest)
        self.files = {"one/SKILL.md": b"name: one", "one/docs/file": b"v1", "two/SKILL.md": b"skip"}
        self.root = skills.base(self.home) / "demo"
        self.sha = "a" * 40
        mock = patch("tooling.skills.fetch", side_effect=lambda *a: (self.sha, snapshot(self.files)))
        mock.start()
        self.addCleanup(mock.stop)

    def cli(self, *args):
        return main(["--repo-root", str(self.home), "--home", str(self.home), "skills", *args])

    def pin(self):
        self.assertEqual(self.cli("update", "demo", "--revision", self.sha, "--apply"), 0)

    def test_restore_and_drift(self):
        self.assertEqual(self.cli("update", "demo", "--apply"), 2)
        self.pin()
        self.assertEqual(self.cli("install"), 0)
        self.assertFalse(self.root.exists())
        self.assertEqual(self.cli("install", "--apply"), 0)
        self.assertEqual(self.cli("install", "--apply"), 0)
        self.assertEqual(list(self.root.iterdir()), [self.root / "one"])
        source = resolve_skill_sources(self.manifest, self.home)["demo"]
        self.assertTrue(source["locked"])
        doc = self.root / "one/docs/file"
        doc.write_bytes(b"edit")
        self.assertEqual(self.cli("status"), 1)
        self.assertEqual(self.cli("install", "--apply"), 2)
        self.assertEqual(doc.read_bytes(), b"edit")
        with self.assertRaises(ValueError):
            resolve_skill_sources(self.manifest, self.home)

    def test_selection_and_report(self):
        self.pin()
        self.files["two/SKILL.md"] = b"ignored"
        self.assertEqual(self.cli("check", "--report"), 0)
        self.assertIsNone(skills.report_issue(self.manifest, self.home))
        self.files["one/docs/file"] = b"new"
        self.assertEqual(self.cli("check", "--report"), 1)
        self.assertTrue(skills.report_issue(self.manifest, self.home))
        self.assertEqual(self.cli("install", "--apply"), 2)
        self.assertFalse(self.root.exists())

    def test_report_source_receipt_survives_weekly_check(self):
        skills.write(self.home / "skills.yaml", {"report": self.spec})
        self.assertEqual(self.cli("update", "report", "--revision", self.sha, "--apply"), 0)
        self.assertEqual(self.cli("install", "--apply"), 0)
        receipt = self.root.parent / "report.yaml"
        original = receipt.read_bytes()
        self.assertIsNone(skills.report_issue(self.manifest, self.home))
        self.assertEqual(self.cli("check", "--report"), 0)
        self.assertEqual(receipt.read_bytes(), original)
        self.assertEqual(self.cli("install", "--apply"), 0)

    def test_concurrent_updates_keep_pins_and_pending_reports_per_source(self):
        specs = {"first": self.spec, "second": dict(self.spec, include=["two"])}
        skills.write(self.home / "skills.yaml", specs)
        barrier = threading.Barrier(2)
        stage = skills.stage

        def together(*args):
            value = stage(*args)
            barrier.wait(timeout=5)
            return value

        def update(key):
            return self.cli("update", key, "--revision", self.sha, "--apply")

        with patch.object(skills, "stage", together), ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(update, specs)), [0, 0])
        self.assertEqual(set(skills.registry(self.manifest)[1]), set(specs))
        self.sha = "b" * 40
        self.files.update({"one/SKILL.md": b"changed", "two/SKILL.md": b"changed too"})
        self.assertEqual(self.cli("check", "--report"), 1)
        self.assertEqual(update("first"), 0)
        issue = skills.report_issue(self.manifest, self.home)
        self.assertIn("second", issue)
        self.assertNotIn("first", issue)
        self.assertEqual(update("second"), 0)
        self.assertIsNone(skills.report_issue(self.manifest, self.home))

    def test_invalid_entries(self):
        for name, data in [("one/../../other", b""), ("one/link", None), ("one/C:bad", b"")]:
            with self.subTest(name=name):
                self.files[name] = data
                self.assertEqual(self.cli("update"), 2)
                del self.files[name]
        self.assertFalse((self.home / "skills.lock.yaml").exists())

    def test_collision(self):
        self.pin()
        self.assertEqual(self.cli("install", "--apply"), 0)
        foreign = self.home / ".agents/skills/one"
        foreign.mkdir(parents=True)
        sources = resolve_skill_sources(self.manifest, self.home)
        _, complete = sync_skill_sources(sources, plat="linux", apply=False)
        self.assertFalse(complete)
        self.assertTrue(foreign.is_dir())

    def test_profile_validation(self):
        with self.assertRaises(ValueError):
            skill_profiles({"hermes_skill_profiles": ["../other"]}, self.home / "config.yaml")
