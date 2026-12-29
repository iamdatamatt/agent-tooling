"""Unit tests for cross-platform sync, prune, drift detection, hooks, and secret hygiene."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml

from tooling.doctor import _check_cli_entry, run_doctor
from tooling.hooks import run_hooks
from tooling.manifest import detect_platform, load_manifest, resolve_mcps, venv_python
from tooling.sync import hermes_config_path, run_sync


class ToolingTests(unittest.TestCase):
    def test_cf_auth_reads_status_even_on_successful_exit(self):
        item = {"name": "cf", "auth_cmd": ["auth", "whoami"]}
        with patch("tooling.doctor.shutil.which", return_value="cf"), patch("tooling.doctor.subprocess.run") as run:
            for value in [True, False, "false", None]:
                run.return_value = subprocess.CompletedProcess([], 0, json.dumps({"authenticated": value}))
                issue, info = _check_cli_entry(item, True)
                self.assertEqual(issue is None, value is True)
                self.assertEqual(info is not None, value is True)
            run.return_value = subprocess.CompletedProcess([], 0, "unexpected private output")
            self.assertEqual(_check_cli_entry(item, True), ("cli `cf` returned an unknown auth status", None))

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.home = self.root / "home"
        self.repo.mkdir()
        self.home.mkdir()
        # Keep the test independent of profile settings on the host.
        self.enterContext(patch.dict(os.environ, {
            "CODEX_HOME": "", "CLAUDE_CONFIG_DIR": "", "LOCALAPPDATA": "",
            "GOOGLE_TOKEN_DIR": "", "BING_WEBMASTER_API_KEY": "",
        }))

        # Minimal manifest + fake .venv python for macOS mock
        (self.repo / "manifest.yaml").write_text(
            """
version: 1
mcp_servers:
  google_data:
    transport: stdio
    script: servers/google_data_mcp.py
    enabled: true
    auth_check: google_oauth
  bing_webmaster:
    transport: stdio
    script: servers/bing_webmaster_mcp.py
    enabled: true
    auth_check: env:BING_WEBMASTER_API_KEY
instructions:
  clis:
    - name: gh
      label: GitHub CLI
      note: Confirm before merge.
""".lstrip(),
            encoding="utf-8",
        )
        mac_py = venv_python(self.repo, plat="mac")
        mac_py.parent.mkdir(parents=True, exist_ok=True)
        mac_py.write_text("#!/bin/sh\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_platform_venv_resolution(self) -> None:
        self.assertTrue(venv_python(self.repo, "win").as_posix().endswith(".venv/Scripts/python.exe"))
        for posix_plat in ("mac", "linux", "wsl"):
            self.assertTrue(venv_python(self.repo, posix_plat).as_posix().endswith(".venv/bin/python"))

    def test_mac_sync_and_prune_preserves_unmanaged(self) -> None:
        # Pre-populate an unmanaged server in Claude
        claude_cfg = self.home / ".claude.json"
        claude_cfg.write_text(
            json.dumps({"mcpServers": {"custom_user_tool": {"url": "https://example.com/mcp"}}}),
            encoding="utf-8",
        )

        # Dry-run should not write
        run_sync(repo_root=self.repo, plat="mac", home=self.home, apply=False)
        self.assertFalse((self.home / ".codex" / "config.toml").exists())

        # Apply sync
        run_sync(repo_root=self.repo, plat="mac", home=self.home, apply=True)
        claude_data = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertIn("google_data", claude_data["mcpServers"])
        self.assertIn("bing_webmaster", claude_data["mcpServers"])
        self.assertIn("custom_user_tool", claude_data["mcpServers"])

        codex_data = tomllib.loads((self.home / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertIn("google_data", codex_data["mcp_servers"])
        self.assertIn(".venv/bin/python", Path(codex_data["mcp_servers"]["google_data"]["command"]).as_posix())

        # Drop bing_webmaster from manifest and prune
        (self.repo / "manifest.yaml").write_text(
            """
version: 1
mcp_servers:
  google_data:
    transport: stdio
    script: servers/google_data_mcp.py
    enabled: true
""".lstrip(),
            encoding="utf-8",
        )
        run_sync(repo_root=self.repo, plat="mac", home=self.home, apply=True, prune=True)
        claude_after = json.loads(claude_cfg.read_text(encoding="utf-8"))
        self.assertNotIn("bing_webmaster", claude_after["mcpServers"])
        self.assertIn("google_data", claude_after["mcpServers"])
        self.assertIn("custom_user_tool", claude_after["mcpServers"])

    @patch("tooling.doctor.shutil.which", return_value="fixture-gh")
    def test_doctor_detects_drift_and_never_prints_secrets(self, _which) -> None:
        secret = "SUPER_SECRET_BING_KEY_1234567890"
        (self.repo / ".env").write_text(f"BING_WEBMASTER_API_KEY={secret}\n", encoding="utf-8")
        # Create fake Google token
        tok = self.home / ".config" / "agent-tooling" / "google" / "workspace" / "google_token.json"
        tok.parent.mkdir(parents=True, exist_ok=True)
        tok.write_text("{}", encoding="utf-8")

        run_sync(repo_root=self.repo, plat="mac", home=self.home, apply=True)

        buf = StringIO()
        with redirect_stdout(buf):
            rc = run_doctor(repo_root=self.repo, plat="mac", home=self.home, verbose=True)
        out = buf.getvalue()
        self.assertEqual(rc, 0, msg=out)
        self.assertNotIn(secret, out)

        # Introduce drift in Agy config
        agy_cfg = self.home / ".gemini" / "config" / "mcp_config.json"
        agy_data = json.loads(agy_cfg.read_text(encoding="utf-8"))
        del agy_data["mcpServers"]["bing_webmaster"]
        agy_cfg.write_text(json.dumps(agy_data), encoding="utf-8")

        buf2 = StringIO()
        with redirect_stdout(buf2):
            rc2 = run_doctor(repo_root=self.repo, plat="mac", home=self.home, quiet=True)
        self.assertEqual(rc2, 1)
        self.assertIn("agy: missing bing_webmaster", buf2.getvalue())

    def test_hooks_install_and_uninstall(self) -> None:
        git_hooks = self.repo / ".git" / "hooks"
        git_hooks.mkdir(parents=True, exist_ok=True)

        run_hooks("install", repo_root=self.repo, plat="linux", home=self.home, apply=True)
        settings = json.loads((self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(len(settings["hooks"]["SessionStart"]), 1)
        cmd = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        post_merge = git_hooks / "post-merge"
        self.assertTrue(post_merge.exists())
        for command in (cmd, post_merge.read_text(encoding="utf-8")):
            args = shlex.split(command, comments=True)
            self.assertEqual(args[:3], [f"PYTHONPATH={self.repo}", str(venv_python(self.repo, "linux")), "-P"])
        if os.name != "nt":
            self.assertTrue(post_merge.stat().st_mode & 0o111)

        run_hooks("uninstall", repo_root=self.repo, plat="linux", home=self.home, apply=True)
        settings_after = json.loads((self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(len(settings_after["hooks"]["SessionStart"]), 0)
        self.assertFalse(post_merge.exists())

    def test_shared_siponefive_sync(self):
        shared = Path(__file__).resolve().parents[1] / "manifest.yaml"
        server = yaml.safe_load(shared.read_text(encoding="utf-8"))["mcp_servers"]["siponefive"]
        (self.repo / "manifest.yaml").write_text(
            yaml.safe_dump({"mcp_servers": {"siponefive": server}}), encoding="utf-8"
        )
        config = hermes_config_path(self.home, "win")
        config.parent.mkdir(parents=True)
        config.write_text("{}\n", encoding="utf-8")
        with redirect_stdout(StringIO()):
            run_sync(repo_root=self.repo, plat="win", home=self.home, apply=True, skip_instructions=True)
        servers = yaml.safe_load(config.read_text(encoding="utf-8"))["mcp_servers"]
        self.assertEqual(servers["siponefive"], {"url": "https://siponefive.com/mcp", "enabled": True})

    def test_http_mcp_sync_idempotent_and_url_alias(self) -> None:
        (self.repo / "manifest.yaml").write_text(
            """
version: 1
mcp_servers:
  openseo:
    transport: http
    url: https://app.openseo.so/mcp
    auth: oauth
    auth_check: oauth
    enabled: true
  maps_code_assist:
    transport: http
    url: https://mapscodeassist.googleapis.com/mcp
    enabled: true
""".lstrip(),
            encoding="utf-8",
        )
        # Pre-populate Codex with an alias key for the same URL
        codex_cfg = self.home / ".codex" / "config.toml"
        codex_cfg.parent.mkdir(parents=True, exist_ok=True)
        codex_cfg.write_text(
            '[mcp_servers.maps-code-assist-mcp]\nurl = "https://mapscodeassist.googleapis.com/mcp"\n',
            encoding="utf-8",
        )

        buf1 = StringIO()
        with redirect_stdout(buf1):
            run_sync(repo_root=self.repo, plat="mac", home=self.home, apply=True)
        out1 = buf1.getvalue()
        self.assertIn("[Codex] SKIP   maps_code_assist (in sync via 'maps-code-assist-mcp')", out1)
        self.assertIn("[Codex] ADD    openseo", out1)

        # Neither MCP config files nor their backups should change.
        def mcp_snapshot():
            configs = (codex_cfg, self.home / ".claude.json", self.home / ".gemini/config/mcp_config.json")
            return {file: file.read_bytes() for path in configs
                    for file in (path, *path.parent.glob(path.name + ".bak-*"))}

        before = mcp_snapshot()
        buf2 = StringIO()
        with redirect_stdout(buf2):
            run_sync(repo_root=self.repo, plat="mac", home=self.home, apply=True)
        self.assertEqual(mcp_snapshot(), before)
        out2 = buf2.getvalue()
        self.assertNotIn("ADD", out2)
        self.assertNotIn("UPDATE", out2)

        claude_data = json.loads((self.home / ".claude.json").read_text(encoding="utf-8"))
        self.assertEqual(claude_data["mcpServers"]["openseo"], {"type": "http", "url": "https://app.openseo.so/mcp"})

        rc = run_doctor(repo_root=self.repo, plat="mac", home=self.home, quiet=True)
        self.assertEqual(rc, 0)

    def test_cli_presence_and_auth_checks(self) -> None:
        (self.repo / "manifest.yaml").write_text(
            """
version: 1
mcp_servers: {}
instructions:
  clis:
    - name: cf
      label: Cloudflare CLI
      required: true
      auth_cmd: ["auth", "whoami"]
    - name: gcloud
      label: Google Cloud CLI
      required: true
      auth_cmd: ["auth", "list"]
      auth_expect_output: true
    - name: optional_tool
      label: Optional Tool
      required: false
""".lstrip(),
            encoding="utf-8",
        )

        # 1. Missing required CLI fails
        with patch("tooling.doctor.shutil.which", side_effect=lambda c: "/usr/bin/cf" if c == "cf" else None):
            with patch("tooling.sync.shutil.which", side_effect=lambda c: "/usr/bin/cf" if c == "cf" else None):
                buf = StringIO()
                with redirect_stdout(buf):
                    rc = run_doctor(repo_root=self.repo, plat="mac", home=self.home)
                self.assertEqual(rc, 1)
                self.assertIn("cli `gcloud` not found on PATH", buf.getvalue())
                self.assertNotIn("optional_tool", buf.getvalue())

        # 2. Auth failure & timeout under --verbose (never leaks stdout/stderr)
        with patch("tooling.doctor.shutil.which", side_effect=lambda c: f"/usr/bin/{c}" if c in ("cf", "gcloud") else None):
            def fake_run(cmd, **kwargs):
                if "cf" in cmd[0]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="SECRET_TOKEN_123", stderr="fixture stderr marker")
                raise subprocess.TimeoutExpired(cmd, 5)

            with patch("tooling.doctor.subprocess.run", side_effect=fake_run):
                buf = StringIO()
                err = StringIO()
                with redirect_stdout(buf), redirect_stderr(err):
                    rc = run_doctor(repo_root=self.repo, plat="mac", home=self.home, verbose=True)
                out = buf.getvalue() + err.getvalue()
                self.assertEqual(rc, 1)
                self.assertIn("cli `cf` not authenticated", out)
                self.assertIn("cli `gcloud` auth check timed out", out)
                self.assertNotIn("SECRET_TOKEN_123", out)
                self.assertNotIn("fixture stderr marker", out)

        # 3. Empty output when auth_expect_output=true fails; non-empty passes
        with patch("tooling.doctor.shutil.which", side_effect=lambda c: f"/usr/bin/{c}" if c in ("cf", "gcloud") else None):
            with patch(
                "tooling.doctor.subprocess.run",
                side_effect=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout='{"authenticated": true}' if "cf" in cmd[0] else "", stderr=""),
            ):
                buf = StringIO()
                with redirect_stdout(buf):
                    rc = run_doctor(repo_root=self.repo, plat="mac", home=self.home, verbose=True)
                self.assertEqual(rc, 1)
                self.assertIn("cli `gcloud` has no active account", buf.getvalue())

            with patch("tooling.doctor.subprocess.run", return_value=subprocess.CompletedProcess(
                [], 0, stdout='{"authenticated": true}', stderr=""
            )):
                buf = StringIO()
                with redirect_stdout(buf):
                    rc = run_doctor(repo_root=self.repo, plat="mac", home=self.home, verbose=True)
                self.assertEqual(rc, 0, msg=buf.getvalue())
                self.assertIn("cli `gcloud`: authenticated", buf.getvalue())

    def test_drift_instructions_use_bootstrapped_python(self) -> None:
        for plat, python in (("linux", ".venv/bin/python"), ("win", r".\.venv\Scripts\python.exe")):
            with self.subTest(plat=plat), redirect_stdout(StringIO()):
                run_sync(repo_root=self.repo, plat=plat, home=self.home, apply=True)
                text = (self.home / ".codex" / "AGENTS.md").read_text(encoding="utf-8")
                self.assertIn(f"`{python} -m tooling doctor --quiet`", text)
                buf = StringIO()
                with patch("tooling.doctor._git_behind_count", return_value=(False, 2, "")), redirect_stdout(buf):
                    run_doctor(repo_root=self.repo, plat=plat, home=self.home, quiet=True)
                self.assertIn(f"`{python} -m tooling sync`", buf.getvalue())
                self.assertNotIn("&& sync", buf.getvalue())

    def test_skill_sources_sync_conflict_and_doctor(self) -> None:
        plat = detect_platform()
        py = venv_python(self.repo, plat)
        py.parent.mkdir(parents=True, exist_ok=True)
        py.touch()
        skills_repo = self.root / "my-skills"
        skills_dir = skills_repo / "skills"
        (skills_dir / "team-one").mkdir(parents=True)
        (skills_dir / "team-one" / "SKILL.md").write_text("# team-one\n", encoding="utf-8")
        (skills_dir / "other-two").mkdir(parents=True)
        (skills_dir / "other-two" / "SKILL.md").write_text("# other-two\n", encoding="utf-8")

        (self.repo / "manifest.yaml").write_text("version: 1\nmcp_servers: {}\n", encoding="utf-8")
        target_a = self.home / ".agents" / "skills"
        target_b = self.home / ".claude" / "skills"
        (self.repo / "manifest.local.yaml").write_text(
            f"""
skill_sources:
  team:
    path: {skills_dir.as_posix()}
    repo_root: {skills_repo.as_posix()}
    prefix: team-
    targets:
      - {target_a.as_posix()}
      - {target_b.as_posix()}
    hermes_external_dir: true
""".lstrip(),
            encoding="utf-8",
        )
        hermes_cfg = hermes_config_path(self.home, plat)
        hermes_cfg.parent.mkdir(parents=True, exist_ok=True)
        hermes_cfg.write_text("mcp_servers: {}\n", encoding="utf-8")

        # Dry-run writes nothing
        run_sync(repo_root=self.repo, plat=plat, home=self.home, apply=False, skip_instructions=True)
        self.assertFalse((target_a / "team-one").exists())

        # Apply creates links for matching prefix only and updates Hermes external_dirs
        run_sync(repo_root=self.repo, plat=plat, home=self.home, apply=True, skip_instructions=True)
        self.assertEqual((target_a / "team-one").resolve(), (skills_dir / "team-one").resolve())
        self.assertFalse((target_a / "other-two").exists())
        self.assertTrue((target_b / "team-one").exists())

        # Second run is idempotent
        buf_idem = StringIO()
        with redirect_stdout(buf_idem):
            run_sync(repo_root=self.repo, plat=plat, home=self.home, apply=True, skip_instructions=True)
        self.assertNotIn("LINK", buf_idem.getvalue())
        self.assertNotIn("ADD", buf_idem.getvalue())

        # Doctor passes cleanly
        buf = StringIO()
        with redirect_stdout(buf):
            rc = run_doctor(repo_root=self.repo, plat=plat, home=self.home, verbose=True)
        self.assertEqual(rc, 0, msg=buf.getvalue())

        # Doctor detects missing link
        link = target_b / "team-one"
        if plat == "win":
            link.rmdir()  # Directory junction
        else:
            link.unlink()
        buf2 = StringIO()
        with redirect_stdout(buf2):
            rc2 = run_doctor(repo_root=self.repo, plat=plat, home=self.home, quiet=True)
        self.assertEqual(rc2, 1)
        self.assertIn("skill_source `team`: missing link", buf2.getvalue())

        # Conflict directory is preserved and reported
        conflict_dir = target_b / "team-one"
        conflict_dir.mkdir(parents=True)
        buf3 = StringIO()
        with redirect_stdout(buf3):
            run_sync(repo_root=self.repo, plat=plat, home=self.home, apply=True, skip_instructions=True)
        self.assertIn("CONFLICT", buf3.getvalue())
        self.assertTrue(conflict_dir.is_dir() and not conflict_dir.is_symlink())


if __name__ == "__main__":
    unittest.main()
