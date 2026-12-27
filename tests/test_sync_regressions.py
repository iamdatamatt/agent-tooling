"""Regression tests for sync using only temporary homes and synthetic configs."""
from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch

import yaml

from tooling import sync


class SyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "preview"
        self.paths = sync.harness_paths(self.home, "linux")
        self.url = "https://example.org/Team?region=West"
        self.http = {"url": self.url}
        self.state = self.root / sync.STATE_FILE
        self.enterContext(patch("tooling.sync.shutil.which", return_value=None))

    def apply(self, servers, *, skills=None, home=None, prune=False, apply=True, expect=0):
        manifest = {"mcp_servers": servers, "skill_sources": skills or {}}
        (self.root / "manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
        output = StringIO()
        with redirect_stdout(output):
            status = sync.run_sync(self.root, "linux", home or self.home, apply=apply, prune=prune)
        self.assertEqual(status, expect, output.getvalue())
        return output.getvalue()

    def hermes(self, servers):
        path = self.paths["hermes"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump({"mcp_servers": servers}), encoding="utf-8")
        return path

    def test_explicit_home_ignores_config_overrides(self):
        other = self.root / "other"
        with patch.dict(os.environ, CODEX_HOME=str(other), CLAUDE_CONFIG_DIR=str(other)):
            self.assertEqual(sync.harness_paths(None, "linux")["codex"], other / "config.toml")
            self.apply({"test": self.http})
        self.assertFalse(other.exists())
        self.assertTrue(self.paths["codex"].exists())
        self.assertTrue(self.paths["claude"].exists())

    def test_toml_preserves_other_tables_comments_and_unicode(self):
        path = self.paths["codex"]
        self.apply({"has.dot and space": self.http, "keep": {"command": "reader"}})
        contents = path.read_text(encoding="utf-8")
        contents = contents.replace('"]', '"] # keep heading')
        path.write_text(contents + '\n[projects]\nname = "keep" # comment\n', encoding="utf-8")
        servers = {"has.dot and space": {"command": "reader", "args": ["🌐"]},
                   "keep": {"command": "reader"}}
        self.apply(servers)
        text = path.read_text(encoding="utf-8")
        self.assertIn("# keep heading", text)
        self.assertIn("# comment", text)
        data = tomllib.loads(text)
        self.assertEqual(data["mcp_servers"], {**servers, "keep": {"command": "reader", "args": []}})
        self.apply({"keep": servers["keep"]}, prune=True)
        result = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(result["projects"], {"name": "keep"})
        self.assertEqual(set(result["mcp_servers"]), {"keep"})

    def test_connection_overrides_stay_with_original_endpoint(self):
        cfg = self.paths["codex"]
        cfg.parent.mkdir(parents=True)
        raw = '[mcp_servers.reader]\nurl = "https://example.org/original"\nenv_http_headers = { X = "SAMPLE" }\n'
        cfg.write_text(raw, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "review of connection settings"):
            self.apply({"reader": self.http})
        self.assertEqual(cfg.read_text(encoding="utf-8"), raw)

    def test_url_case_preserved(self):
        self.assertEqual(sync.norm_url("HTTPS://EXAMPLE.ORG/Team?region=West"), self.url)
        self.assertNotEqual(sync.norm_url(self.url.lower()), self.url)
        self.assertNotEqual(sync.norm_url(self.url.replace("West", "west")), self.url)

    def test_rename_with_prune_keeps_live_registration(self):
        self.hermes({})
        self.apply({"old": self.http})
        self.apply({"new": self.http}, prune=True)
        for label, path in self.paths.items():
            raw = path.read_text(encoding="utf-8")
            if label == "codex":
                entries = tomllib.loads(raw)["mcp_servers"]
            elif label == "hermes":
                entries = yaml.safe_load(raw)["mcp_servers"]
            else:
                entries = json.loads(raw)["mcpServers"]
            self.assertEqual(set(entries), {"new"})
            self.assertEqual(entries["new"]["url"], self.url)

    def test_canonical_name_is_previewed_and_not_claimed(self):
        path = self.paths["codex"]
        path.parent.mkdir(parents=True)
        initial = f'[mcp_servers.legacy]\nurl = "{self.url}"\n'
        path.write_text(initial)
        config = {"current": {**self.http, "canonical_name": True}}
        self.assertIn("RENAME legacy -> current", self.apply(config, apply=False))
        self.assertEqual(path.read_text(), initial)
        self.apply(config)
        self.assertNotIn("RENAME", self.apply(config))
        self.apply({}, prune=True)
        self.assertEqual(tomllib.loads(path.read_text())["mcp_servers"], {"current": self.http})

    def test_canonical_name_rejects_ambiguous_and_private_aliases(self):
        path = self.paths["claude"]
        path.parent.mkdir(parents=True)
        for old in ({"one": self.http, "two": self.http}, {"one": {**self.http, "headers": {}}},
                    {"one": {**self.http, "disabled": True}}):
            path.write_text(json.dumps({"mcpServers": old}))
            with self.assertRaises(sync.ConnectionConflict):
                self.apply({"current": {**self.http, "canonical_name": True}})
            self.assertEqual(json.loads(path.read_text())["mcpServers"], old)

    def test_app_managed_exclusion_is_codex_only(self):
        from tooling.doctor import run_doctor
        from tooling.manifest import load_manifest

        self.apply({})
        local = self.root / "manifest.local.yaml"
        local.write_text("codex_app_managed_mcps: [node_repl]")
        codex = self.paths["codex"]
        codex.parent.mkdir(parents=True, exist_ok=True)
        original = '[mcp_servers.node_repl]\ncommand = "app"\n[mcp_servers.other]\ncommand = "test"\n'
        codex.write_text(original)
        claude = self.paths["claude"]
        claude.parent.mkdir(parents=True, exist_ok=True)
        claude.write_text(json.dumps({"mcpServers": {"node_repl": {"command": "app"}}}))
        self.apply({}, prune=True)
        self.assertEqual(codex.read_text(), original)
        with redirect_stdout(StringIO()) as out:
            run_doctor(self.root, "linux", self.home)
        self.assertIn("codex: app-managed MCPs excluded from sync: node_repl", out.getvalue())
        self.assertIn("codex: review local MCPs for sharing or retirement: other", out.getvalue())
        self.assertIn("claude: review local MCPs for sharing or retirement: node_repl", out.getvalue())
        local.write_text("codex_app_managed_mcps: [node_repl]\nmcp_servers: {node_repl: {}}")
        with self.assertRaisesRegex(ValueError, "codex_app_managed_mcps"):
            load_manifest(self.root)

    def test_extras_are_advisory_but_canonical_name_drift_is_reported(self):
        from tooling.doctor import run_doctor

        python = self.root / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.touch()
        self.apply({"current": {**self.http, "canonical_name": True}})
        path = self.paths["claude"]
        config = json.loads(path.read_text())
        servers = config["mcpServers"]
        servers["local"] = {"command": "demo"}
        servers["off"] = {"command": "disabled", "enabled": False}
        path.write_text(json.dumps(config))
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(run_doctor(self.root, "linux", self.home), 0)
        self.assertIn("review local MCPs for sharing or retirement: local", out.getvalue())
        self.assertNotIn("local, off", out.getvalue())
        servers["old"] = servers.pop("current")
        path.write_text(json.dumps(config))
        with redirect_stdout(StringIO()) as out:
            self.assertEqual(run_doctor(self.root, "linux", self.home), 1)
        self.assertIn("rename old to current", out.getvalue())

    def test_alias_changing_its_endpoint_cannot_satisfy_another_server(self):
        self.apply({"old": self.http})
        self.apply({"new": self.http, "old": {"url": "https://example.org/other"}})
        servers = json.loads(self.paths["claude"].read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(servers["new"]["url"], self.url)
        self.assertNotEqual(servers["new"]["url"], servers["old"]["url"])

    def test_deferred_prune_is_local_and_respects_modified_entries(self):
        self.apply({"old": self.http})
        state = self.state.read_text(encoding="utf-8")
        self.assertNotIn(self.url, state)
        self.assertNotIn(str(self.home), state)
        other = self.root / "other"
        other.mkdir()
        path = other / ".claude.json"
        original = json.dumps({"mcpServers": {"old": self.http}})
        path.write_text(original, encoding="utf-8")
        self.apply({}, home=other, prune=True)
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.apply({})
        self.paths["claude"].write_text(original, encoding="utf-8")  # removed type
        actions = self.apply({}, prune=True)
        self.assertIn("[Claude] KEEP", actions)
        self.assertIn("[Codex] PRUNE", actions)
        self.assertEqual(self.paths["claude"].read_text(encoding="utf-8"), original)

    def test_unmanaged_and_legacy_names_are_never_claimed(self):
        self.state.write_text(json.dumps({"owned_mcps": ["old"]}), encoding="utf-8")
        path = self.hermes({"old": self.http})
        self.apply({"old": self.http})
        self.apply({}, prune=True)
        self.assertIn("old", yaml.safe_load(path.read_text(encoding="utf-8"))["mcp_servers"])

    def test_hermes_auth_disabled_and_transport_switches(self):
        path = self.hermes({"test": {**self.http, "enabled": False, "timeout": 5}})

        def entry():
            return yaml.safe_load(path.read_text(encoding="utf-8"))["mcp_servers"]["test"]

        self.apply({"test": {**self.http, "auth": "oauth"}})
        self.assertTrue(entry()["enabled"])
        self.assertEqual(entry()["auth"], "oauth")
        with (patch("tooling.sync.shutil.which", return_value="hermes"),
              patch("tooling.sync.hermes_config_path", return_value=path),
              patch("tooling.sync.subprocess.run") as cli):
            self.apply({"test": {"command": "reader"}})
            self.assertEqual(entry(), {"command": "reader", "args": [], "enabled": True, "timeout": 5})
            self.apply({"test": self.http})
            self.assertEqual(entry(), {**self.http, "enabled": True, "timeout": 5})
            cli.assert_not_called()

    def test_hermes_cli_reinstalls_and_prunes_again(self):
        path = self.hermes({})
        self.apply({"test": self.http})

        def set_enabled(command, check):
            self.assertTrue(check)
            self.assertEqual(command[:-1], ["hermes", "config", "set", "mcp_servers.test.enabled"])
            server = {**self.http, "enabled": json.loads(command[-1])}
            self.hermes({"test": server})

        with (patch("tooling.sync.shutil.which", return_value="hermes"),
              patch("tooling.sync.hermes_config_path", return_value=path),
              patch("tooling.sync.subprocess.run", side_effect=set_enabled) as cli):
            self.apply({}, prune=True)
            self.apply({}, prune=True)
            self.apply({"test": self.http})
            self.apply({}, prune=True)
        self.assertEqual([call.args[0][-1] for call in cli.call_args_list], ["false", "true", "false"])

    def test_backup_collision_and_unchanged_instructions(self):
        path = self.hermes({})
        first = sync.backup_file(path)
        self.hermes({"test": self.http})
        second = sync.backup_file(path)
        self.assertNotEqual(first, second)
        self.assertNotEqual(first.read_bytes(), second.read_bytes())
        self.apply({})
        self.assertIn("[Claude Instr] SKIP", self.apply({}))
        self.assertFalse(list(self.home.rglob("*.md.bak-*")))

    def test_junction_fallback(self):
        path = Mock()
        path.is_symlink.return_value = False
        path.lstat.return_value.st_reparse_tag = 123
        with (patch.object(sync.stat, "IO_REPARSE_TAG_MOUNT_POINT", 123, create=True),
              patch.object(sync.os.path, "isjunction", None, create=True)):
            self.assertTrue(sync._is_link_or_junction(path))
            path.lstat.return_value.st_reparse_tag = 0
            self.assertFalse(sync._is_link_or_junction(path))

    def test_skill_failures_preserve_last_success_and_target(self):
        self.apply({})
        last_sync = sync.load_sync_state(self.root)["last_sync"]
        target = self.home / "skills"
        sources = {name: {"path": name, "targets": ["skills"]} for name in ("first", "second")}
        self.apply({}, skills=sources, expect=1)
        for name in sources:
            source = self.home / name / "item"
            source.mkdir(parents=True)
            (source / "SKILL.md").touch()
        for apply in (False, True):
            output = self.apply({}, skills=sources, apply=apply, expect=1)
            self.assertIn("CONFLICT", output)
            self.assertFalse(os.path.lexists(target / "item"))
        (target / "item").mkdir(parents=True)
        self.apply({}, skills={"first": sources["first"]}, expect=1)
        self.assertFalse((target / "item").is_symlink())
        self.assertEqual(sync.load_sync_state(self.root)["last_sync"], last_sync)
