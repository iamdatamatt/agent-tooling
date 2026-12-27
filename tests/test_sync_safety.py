"""Exercise failure paths against disposable checkouts and client profiles."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from filelock import FileLock
import yaml

from tooling import sync
from tooling.__main__ import main


class SyncSafety(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "home"
        self.paths = sync.harness_paths(self.home, "linux")
        self.manifest = self.root / "manifest.yaml"
        self.manifest.write_text("mcp_servers: {demo: {url: 'https://example.org'}}\n")
        self.local = self.root / "manifest.local.yaml"
        self.state = self.root / sync.STATE_FILE
        self.enterContext(patch("tooling.sync.shutil.which", return_value=None))
        self.log = self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(redirect_stderr(self.log))

    def cli(self, *args):
        return main(["--repo-root", str(self.root), "--home", str(self.home), "--platform", "linux", *args])

    def test_connection_fields_cannot_follow_a_changed_target(self):
        for label, field in [("Codex", "http_headers_helper"), ("Claude", "headersHelper"),
                             ("Codex", "oauth_client_id"), ("Claude", "oauth"), ("Codex", "future_auth")]:
            with self.subTest(label=label, field=field):
                path = self.paths[label.lower()]
                path.parent.mkdir(parents=True, exist_ok=True)
                raw = ('[mcp_servers.demo]\nurl="https://example.org"\n' + field + '="helper"\n'
                       if label == "Codex" else json.dumps({"mcpServers": {
                           "demo": {"url": "https://example.org", field: "helper"}}}))
                path.write_bytes(raw.encode())
                spec = {"transport": "http", "url": "https://example.org"}
                sync.sync_mcp_file(label, path, {"demo": spec}, {}, False, True)
                self.assertEqual(path.read_bytes(), raw.encode())
                for apply in [False, True]:
                    with self.assertRaises(sync.ConnectionConflict):
                        sync.sync_mcp_file(label, path, {"demo": dict(spec, url="https://other.example")}, {},
                                           False, apply)
                    self.assertEqual(path.read_bytes(), raw.encode())

    def test_doctor_only_requires_previously_managed_active_profiles(self):
        interpreter = self.root / ".venv/bin/python"
        interpreter.parent.mkdir(parents=True)
        interpreter.touch()
        self.assertEqual(self.cli("doctor"), 0)
        self.assertEqual(self.cli("sync", "--apply"), 0)
        self.paths["agy"].unlink()
        self.assertEqual(self.cli("doctor"), 1)
        self.assertIn("agy: previously managed configuration missing", self.log.getvalue())
        self.local.write_text("disabled_clients: [agy]")
        self.assertEqual(self.cli("doctor"), 0)
        self.paths["codex"].unlink()
        self.assertEqual(self.cli("doctor"), 1)
        self.assertIn("codex: previously managed configuration missing", self.log.getvalue())

    def test_google_setup_groups_shared_login_and_preserves_single_service(self):
        services = {"google_data": "ga4_gsc", "google_workspace": "workspace"}
        for names in [list(services), ["google_workspace"], ["google_data"]]:
            self.manifest.write_text(yaml.safe_dump({"mcp_servers": {
                name: dict(command="demo", auth_check="google_oauth") for name in names}}))
            self.log.seek(0)
            self.log.truncate()
            with patch.dict(os.environ, GOOGLE_TOKEN_DIR=str(self.root / "empty")):
                self.assertEqual(self.cli("doctor"), 1)
            output = self.log.getvalue()
            self.assertEqual(output.count("Google OAuth not configured"), 1)
            if len(names) > 1:
                self.assertIn("--preset all", output)
                self.assertIn("--account <data-name>", output)
                self.assertIn("--account <workspace-name>", output)
            else:
                self.assertIn("--preset " + services[names[0]], output)
                self.assertNotIn("--preset all", output)

    def test_disabled_names_and_aliases_are_preserved(self):
        path = self.paths["codex"]
        path.parent.mkdir(parents=True)
        for name in ("demo", "other"):
            for option in ("enabled=false", "disabled=true"):
                text = f'[mcp_servers.{name}]\nurl="https://example.org"\n{option}\n'
                path.write_bytes(text.encode())
                for flags in [(), ("--apply",)]:
                    self.assertEqual(self.cli("sync", *flags), 1)
                    self.assertIn("review disabled", self.log.getvalue())
                    self.assertEqual(path.read_bytes(), text.encode())
                self.assertEqual(self.cli("doctor"), 1)
                self.assertIn("demo disabled", self.log.getvalue())

    def test_invalid_pruning_never_mutates_state_or_clients(self):
        self.assertEqual(self.cli("sync", "--apply"), 0)
        original = self.manifest.read_bytes()
        before = {p: p.read_bytes() for p in [self.state, *self.paths.values()] if p.exists()}
        for base, local in [("", ""), ("version: 1", "mcp_servers: {}"), ("mcp_servers: []", ""),
                            ("mcp_servers: {demo: null}", "mcp_servers: {demo: {enabled: false}}"),
                            (None, "mcp_servers: {demo: null}"), (None, "mcp_servers: {demo: 'no'}"),
                            (None, "mcp_servers: {demo: {enabled: 0}}")]:
            with self.subTest(base=base, local=local):
                self.manifest.write_bytes(original if base is None else base.encode())
                self.local.write_text(local)
                self.assertEqual(self.cli("sync", "--prune", "--apply"), 1)
                self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.local.write_text("mcp_servers: {demo: {enabled: false}}")
        self.assertEqual(self.cli("sync", "--prune", "--apply"), 0)
        self.assertNotIn("demo", self.paths["codex"].read_text())

    def test_yaml_errors_hide_source_lines(self):
        bad = "private: [synthetic-private-text\n"
        self.local.write_text(bad)
        for cmd in [("sync",), ("doctor",), ("skills", "status"), ("instructions", "show", "shared")]:
            with self.subTest(cmd=cmd):
                self.log.seek(0)
                self.log.truncate()
                try:
                    result = self.cli(*cmd)
                except SystemExit as exc:
                    result = exc.code
                self.assertNotEqual(result, 0)
                self.assertIn("Invalid YAML", self.log.getvalue())
                self.assertNotIn("synthetic-private-text", self.log.getvalue())
        self.local.unlink()
        config = self.paths["hermes"]
        config.parent.mkdir(parents=True)
        config.write_text(bad)
        for cmd in ("sync", "doctor"):
            self.assertEqual(self.cli(cmd), 1)
            self.assertNotIn("synthetic-private-text", self.log.getvalue())

    def test_guidance_changed_or_created_during_apply(self):
        path = self.paths["codex"].with_name("AGENTS.md")
        path.parent.mkdir(parents=True)
        for original in (None, "local\r\n"):
            if original is not None:
                path.write_bytes(original.encode())
            plan = sync.instruction_changes(self.paths, {}, self.root, "linux", {}, self.home)
            path.write_text("intervening edit")
            with self.assertRaises((ValueError, FileExistsError)):
                sync.sync_instructions(plan, True)
            self.assertEqual(path.read_text(), "intervening edit")

    def test_invalid_hermes_directory_shape_is_never_rewritten(self):
        cfg = self.paths["hermes"]
        cfg.parent.mkdir(parents=True)
        sources = {"demo": {"path": self.root, "hermes_external_dir": True}}
        for value in ("demo", "", False, ["path", 1]):
            raw = yaml.safe_dump({"skills": {"external_dirs": value}}).encode()
            cfg.write_bytes(raw)
            for apply in (False, True):
                with self.assertRaises(ValueError):
                    sync.sync_hermes_external_dirs(cfg, sources, apply)
                self.assertEqual(cfg.read_bytes(), raw)

    def test_partial_hermes_cli_retry_preserves_ownership(self):
        path = self.paths["hermes"]
        path.parent.mkdir(parents=True)
        path.write_text("{}")
        self.manifest.write_text("mcp_servers: {a: {url: 'https://a.example'}, b: {url: 'https://b.example'}}")
        def command(args, check):
            _, name, field = args[-2].split(".")
            if name == "b":
                raise subprocess.CalledProcessError(1, args)
            data = yaml.safe_load(path.read_text())
            data.setdefault("mcp_servers", {}).setdefault(name, {})[field] = yaml.safe_load(args[-1])
            path.write_text(yaml.safe_dump(data))

        with (patch("tooling.sync.shutil.which", return_value="hermes"),
              patch("tooling.sync.hermes_config_path", return_value=path),
              patch("tooling.sync.subprocess.run", side_effect=command)):
            self.assertEqual(self.cli("sync", "--apply"), 1)
        self.assertEqual(list(yaml.safe_load(path.read_text())["mcp_servers"]), ["a"])
        self.assertEqual(self.cli("sync", "--apply"), 0)
        self.manifest.write_text("mcp_servers: {}")
        self.assertEqual(self.cli("sync", "--apply", "--prune"), 0)
        self.assertEqual(yaml.safe_load(path.read_text())["mcp_servers"], {})

    def test_sync_lock_spans_state_read_and_atomic_commit(self):
        start = threading.Barrier(2)
        original = sync.load_sync_state
        def load(root):
            with self.assertRaises(TimeoutError):
                FileLock(str(self.state) + ".lock", timeout=0).acquire()
            return original(root)

        def apply(home):
            start.wait(timeout=5)
            return sync.run_sync(self.root, "linux", home, apply=True)

        with patch.object(sync, "load_sync_state", load), ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(apply, [self.home, self.root / "other"])), [0, 0])
        self.assertEqual(len(original(self.root)["managed"]), 6)
        before = self.state.read_bytes()
        with patch("tooling.sync.os.replace", side_effect=OSError), self.assertRaises(OSError):
            sync.save_sync_state({}, self.root)
        self.assertEqual(self.state.read_bytes(), before)

    def test_same_second_backups_keep_latest_five(self):
        path = self.root / "example"
        with patch("tooling.sync.dt.datetime") as clock:
            clock.now.side_effect = [datetime(2026, 2, 1, microsecond=i) for i in range(6)]
            for i in range(6):
                path.write_text(str(i))
                sync.backup_file(path)
        self.assertEqual([p.read_text() for p in sorted(self.root.glob("example.bak-*"))], list("12345"))

    @unittest.skipIf(os.name == "nt", "POSIX symlinks")
    def test_link_update_failure_preserves_original(self):
        old, new, target = self.root / "old", self.root / "new", self.root / "target"
        for folder in [old, new / "demo", target]:
            folder.mkdir(parents=True)
        (new / "demo/SKILL.md").touch()
        link = target / "demo"
        link.symlink_to(old)
        sources = {"test": {"path": new, "targets": [target]}}
        for method in ("_make_dir_link", "os.replace"):
            with patch("tooling.sync." + method, side_effect=OSError), self.assertRaises(OSError):
                sync.sync_skill_sources(sources, "linux", True)
            self.assertEqual(link.resolve(), old)
        sync.sync_skill_sources(sources, "linux", True)
        self.assertEqual(link.resolve(), new / "demo")
