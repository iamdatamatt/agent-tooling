"""Unit tests for cross-platform sync, prune, drift detection, hooks, and secret hygiene."""
from __future__ import annotations

import json
import os
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from tooling.doctor import run_doctor
from tooling.hooks import run_hooks
from tooling.manifest import load_manifest, resolve_mcps, venv_python
from tooling.sync import run_sync


class ToolingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.home = self.root / "home"
        self.repo.mkdir()
        self.home.mkdir()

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

    def test_doctor_detects_drift_and_never_prints_secrets(self) -> None:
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
        post_merge = git_hooks / "post-merge"
        self.assertTrue(post_merge.exists())
        if os.name != "nt":
            self.assertTrue(post_merge.stat().st_mode & 0o111)

        run_hooks("uninstall", repo_root=self.repo, plat="linux", home=self.home, apply=True)
        settings_after = json.loads((self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(len(settings_after["hooks"]["SessionStart"]), 0)
        self.assertFalse(post_merge.exists())


if __name__ == "__main__":
    unittest.main()
