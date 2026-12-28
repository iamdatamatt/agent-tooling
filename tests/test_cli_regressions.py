"""CLI regressions exercised with temporary profiles and no live services."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tooling.__main__ import main
from tooling.doctor import _git_behind_count, _skill_git_scope, run_doctor
from tooling.hooks import _claude_hook_command, _shell_path, run_hooks
from tooling.manifest import REPO_ROOT, load_manifest, resolve_mcps, venv_python


class CliRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = root / "home"
        self.repo = root / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        # A caller may be inside a Git hook with another index and worktree.
        self.enterContext(patch.dict(os.environ))
        for key in list(os.environ):
            if key.upper().startswith("GIT_"):
                del os.environ[key]
        os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                          GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.hooksPath",
                          GIT_CONFIG_VALUE_0=str(root / "empty-hooks"))
        self.enterContext(patch.dict(os.environ, {
            "CODEX_HOME": "", "CLAUDE_CONFIG_DIR": "", "LOCALAPPDATA": "",
            "GOOGLE_TOKEN_DIR": "", "BING_WEBMASTER_API_KEY": "",
        }))

    @unittest.skipUnless(os.name == "nt", "uses native Windows PowerShell")
    def test_windows_bootstrap_tries_launcher_after_old_python(self):
        script = self.repo / "bootstrap.ps1"
        shutil.copyfile(REPO_ROOT / "bootstrap.ps1", script)
        (self.repo / "python.cmd").write_text("@exit /b 1\n")
        (self.repo / "py.cmd").write_text(
            '@if "%1"=="-c" exit /b 0\n@echo %* > selected.txt\n@exit /b 0\n')
        shell = shutil.which("powershell.exe")
        subprocess.run([shell, "-NoProfile", "-NonInteractive", "-File", str(script), "--upgrade"],
                       env={**os.environ, "PATH": str(self.repo)}, check=True, timeout=15)
        self.assertEqual((self.repo / "selected.txt").read_text().strip(), "-m tooling bootstrap --upgrade")

    def test_fixture_ignores_an_inherited_git_index(self):
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.home, stderr=subprocess.PIPE)

        git("init", "-b", "main")
        git("-c", "user.name=Fixture", "-c", "user.email=test@example.org",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "base")
        staged = self.home / "other.txt"
        staged.write_text("staged")
        git("add", "other.txt")

        def snapshot():
            return git("rev-parse", "HEAD"), git("diff", "--cached"), staged.read_bytes()

        before = snapshot()
        with patch.dict(os.environ, GIT_DIR=str(self.home / ".git"), GIT_WORK_TREE=str(self.home),
                        GIT_INDEX_FILE=str(self.home / ".git/index")):
            case = type(self)("test_plugin_drift_ignores_unrelated_commits_and_local_files")
            result = case.run()
            self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual(snapshot(), before)

    def test_bootstrap_help_without_site_packages(self) -> None:
        result = subprocess.run(
            [sys.executable, "-E", "-S", "-m", "tooling", "bootstrap", "--help"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--upgrade", result.stdout)

    def test_common_options_before_and_after_sync(self) -> None:
        options = ["--home", str(self.home), "--repo-root", str(self.repo), "--platform", "wsl"]
        for argv in ([*options, "sync"], ["sync", *options], [*options[:2], "sync", *options[2:]]):
            with self.subTest(argv=argv), patch("tooling.sync.run_sync", return_value=0) as sync:
                self.assertEqual(main(argv), 0)
                sync.assert_called_once_with(
                    repo_root=self.repo, home=self.home, plat="wsl",
                    apply=False, prune=False, skip_instructions=False,
                )

    def test_git_hooks_preserve_existing_user_scripts(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(parents=True)
        scripts = {
            hooks / name: f"#!/bin/sh\necho custom-{name}\n".encode()
            for name in ("post-merge", "post-checkout")
        }
        for path, script in scripts.items():
            path.write_bytes(script)
        for action in ("install", "uninstall"):
            with self.subTest(action=action), redirect_stdout(StringIO()):
                run_hooks(action, repo_root=self.repo, plat="linux", home=self.home, apply=True)
                for path, script in scripts.items():
                    self.assertEqual(path.read_bytes(), script)

    def test_git_uninstall_only_removes_unmodified_legacy_scripts(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(parents=True)
        py = venv_python(self.repo, "linux")
        legacy = (
            "#!/bin/sh\n# agent-tooling drift check\n"
            f'PYTHONPATH="{self.repo}" "{py}" -m tooling doctor --quiet || true\n'
        ).encode()
        edited = legacy + b"echo custom action\n"
        (hooks / "post-merge").write_bytes(legacy)
        (hooks / "post-checkout").write_bytes(edited)
        with redirect_stdout(StringIO()):
            run_hooks("uninstall", repo_root=self.repo, plat="linux", home=self.home, apply=True)
        self.assertFalse((hooks / "post-merge").exists())
        self.assertEqual((hooks / "post-checkout").read_bytes(), edited)

    def test_git_hooks_replace_original_scripts(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(parents=True)
        py = venv_python(self.repo, "linux")
        original = f'#!/bin/sh\n# agent-tooling drift check\n"{py}" -m tooling doctor --quiet || true\n'.encode()
        path = hooks / "post-merge"
        for action in ("install", "uninstall"):
            with self.subTest(action=action), redirect_stdout(StringIO()):
                path.write_bytes(original)
                run_hooks(action, repo_root=self.repo, plat="linux", home=self.home, apply=True)
                if action == "install":
                    self.assertIn(b" -P -m tooling", path.read_bytes())
                else:
                    self.assertFalse(path.exists())

    def test_claude_hooks_keep_neighboring_actions_and_matchers(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        settings.parent.mkdir()
        py = venv_python(self.repo, "linux")
        legacy = {"type": "command", "command": f'PYTHONPATH="{self.repo}" "{py}" -m tooling doctor --quiet'}
        before = {"type": "command", "command": "echo starting"}
        after = {"type": "command", "command": "echo tooling doctor"}
        group = {"matcher": "startup", "hooks": [before, legacy, after]}
        settings.write_text(json.dumps({"hooks": {"SessionStart": [group]}}), encoding="utf-8")

        for action in ("install", "install", "uninstall"):
            with self.subTest(action=action), redirect_stdout(StringIO()):
                run_hooks(action, repo_root=self.repo, plat="linux", home=self.home, apply=True)
                groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
                self.assertIn({"matcher": "startup", "hooks": [before, after]}, groups)
                self.assertEqual(sum(len(g["hooks"]) for g in groups), 2 if action == "uninstall" else 3)

    def test_claude_hook_replaces_every_legacy_command(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        settings.parent.mkdir()
        for plat in ("linux", "win"):
            current = _claude_hook_command(self.repo, plat)
            # Preserve historical formats even if the production matcher drops one.
            py = venv_python(self.repo, plat)
            legacy = [f'"{py}" -m tooling doctor --quiet']
            if plat == "win":
                legacy.extend([
                    f'"{py}" -c "import sys; sys.path.insert(0, {self.repo.as_posix()!r}); '
                    'from tooling.__main__ import main; raise SystemExit(main())" doctor --quiet',
                    f'"{py}" -I -c "import sys; sys.path.insert(0, sys.argv.pop(1)); '
                    f'from tooling.__main__ import main; raise SystemExit(main())" "{self.repo}" doctor --quiet',
                ])
            else:
                legacy.extend([
                    f'PYTHONPATH="{self.repo}" "{py}" -m tooling doctor --quiet',
                    f'PYTHONPATH={_shell_path(self.repo)} {_shell_path(py)} -P -m tooling doctor --quiet',
                ])
            self.assertNotIn(current, legacy)
            for command in legacy:
                for action, expected in (("install", [current]), ("uninstall", [])):
                    with self.subTest(plat=plat, command=command, action=action), redirect_stdout(StringIO()):
                        group = {"hooks": [{"type": "command", "command": command}]}
                        settings.write_text(json.dumps({"hooks": {"SessionStart": [group]}}), encoding="utf-8")
                        run_hooks(action, repo_root=self.repo, plat=plat, home=self.home, apply=True)
                        groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
                        self.assertEqual([h["command"] for g in groups for h in g["hooks"]], expected)

    def test_claude_hook_reports_drift_without_failing(self) -> None:
        package = self.repo / "tooling"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "__main__.py").write_text(
            "def main():\n    print('DRIFT')\n    return 1\n"
            "if __name__ == '__main__':\n    raise SystemExit(main())\n", encoding="utf-8",
        )
        plat = "win" if os.name == "nt" else "linux"
        for hook_plat in {plat, "win"}:
            with self.subTest(plat=hook_plat), patch("tooling.hooks.venv_python", return_value=Path(sys.executable)):
                command = _claude_hook_command(self.repo, hook_plat)
                result = subprocess.run(command, shell=True, capture_output=True, text=True, cwd=self.home)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, "DRIFT"), result.stderr)

    def test_doctor_continues_after_malformed_harness_config(self) -> None:
        py = venv_python(self.repo, "linux")
        py.parent.mkdir(parents=True)
        py.touch()
        (self.repo / "manifest.yaml").write_text(
            "mcp_servers:\n  fixture: {url: 'https://example.org/mcp'}\n"
            "skill_sources:\n  team: {path: missing, repo_root: missing}\n", encoding="utf-8",
        )
        agy = self.home / ".gemini" / "config" / "mcp_config.json"
        agy.parent.mkdir(parents=True)
        agy.write_text("{}", encoding="utf-8")
        for name, relative, invalid in (
            ("claude", ".claude.json", '{"fixture-marker":'),
            ("codex", ".codex/config.toml", "[fixture-marker"),
            ("hermes", ".hermes/config.yaml", "fixture-marker: ["),
        ):
            with self.subTest(name=name):
                path = self.home / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(invalid, encoding="utf-8")
                output = StringIO()
                try:
                    with redirect_stdout(output), redirect_stderr(output):
                        rc = run_doctor(repo_root=self.repo, plat="linux", home=self.home, quiet=True)
                finally:
                    path.unlink()
                message = output.getvalue()
                self.assertEqual(rc, 1)
                self.assertEqual(len(message.splitlines()), 1, message)
                self.assertIn(name, message)
                self.assertIn("agy: missing fixture", message)
                self.assertNotIn("fixture-marker", message)

    def test_plugin_drift_ignores_unrelated_commits_and_local_files(self) -> None:
        def git(*args):
            subprocess.run(
                ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org",
                 "-c", "commit.gpgsign=false", *args],
                cwd=self.repo, check=True, capture_output=True,
            )

        plugin = self.repo / "plugins/example"
        skills = plugin / "skills"
        skills.mkdir(parents=True)
        scope = _skill_git_scope(self.repo, skills)
        self.assertEqual(scope, "plugins/example")
        self.assertIsNone(_skill_git_scope(plugin, skills))
        self.assertIsNone(_skill_git_scope(self.repo, self.repo / "skills"))
        git("init", "-b", "main")
        git("commit", "--allow-empty", "-m", "base")
        git("branch", "installed")
        git("remote", "add", "origin", ".")
        unrelated = self.repo / "other.txt"
        unrelated.write_text("remote")
        git("add", ".")
        git("commit", "-m", "unrelated")
        git("checkout", "installed")
        git("branch", "--set-upstream-to=main")
        unrelated.write_text("local")
        cache = self.home / "cache"
        infos = []
        self.assertEqual(_git_behind_count(self.repo, cache, scope=scope, infos=infos), (False, 0, ""))
        self.assertIn("full repo: 1 behind upstream, uncommitted changes", infos[0])
        self.assertEqual(_git_behind_count(self.repo, cache), (True, 1, ""))

        unrelated.unlink()
        git("checkout", "main")
        (plugin / "shared.js").write_text("script")
        git("add", ".")
        git("commit", "-m", "plugin change outside skills")
        git("checkout", "installed")
        skills.mkdir(parents=True, exist_ok=True)
        (skills / "local.md").write_text("local")
        self.assertEqual(_git_behind_count(self.repo, cache, scope=scope), (True, 1, ""))

        # A pruned tracking branch should still expose incoming plugin changes.
        git("fetch", "origin")
        git("branch", "--set-upstream-to=origin/installed")
        self.assertEqual(_git_behind_count(self.repo, cache, scope=scope), (True, 0, ""))
        git("branch", "-dr", "origin/installed")
        infos.clear()
        self.assertEqual(_git_behind_count(self.repo, cache, scope=scope, infos=infos), (True, 1, ""))
        self.assertIn("comparing against origin/main", infos[0])
        self.assertIn("2 behind origin/main", infos[1])
        self.assertIn("upstream comparison failed", _git_behind_count(self.repo, cache)[2])
        git("branch", "-dr", "origin/main")
        self.assertIn("origin/main comparison", _git_behind_count(self.repo, cache, scope=scope)[2])
        git("branch", "--unset-upstream")
        self.assertIn("no configured upstream", _git_behind_count(self.repo, cache, scope=scope)[2])

    def test_git_fetch_retries_failure_then_caches_success(self) -> None:
        (self.repo / ".git").mkdir()
        fetches = []

        def fake_git(cmd, **kwargs):
            if "fetch" in cmd:
                fetches.append(cmd)
                if len(fetches) == 1:
                    if kwargs.get("check"):
                        raise subprocess.CalledProcessError(1, cmd)
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="offline")
            return subprocess.CompletedProcess(cmd, 0, stdout="0" if "rev-list" in cmd else "", stderr="")

        with patch("tooling.doctor.subprocess.run", side_effect=fake_git):
            for expected in (1, 2, 2):
                note = _git_behind_count(self.repo, scope="plugins/example")[2]
                self.assertEqual(note, "Git fetch origin failed (Git exit 1)" if expected == 1 else "")
                self.assertEqual(len(fetches), expected)

    def test_plugin_fetch_cache_tracks_checkout_and_remote(self):
        other = self.home / "other"
        for path in [self.repo, other]:
            (path / ".git").mkdir(parents=True)
        calls = []
        remote = "https://private.example/one"

        def git(cmd, **kwargs):
            calls.append(cmd)
            value = remote if "get-url" in cmd else "0" if "rev-list" in cmd else ""
            return subprocess.CompletedProcess(cmd, 0, stdout=value)

        cache = self.home / "cache"
        with patch("tooling.doctor.subprocess.run", side_effect=git):
            for scope in ["plugins/a", "plugins/b"]:
                _git_behind_count(self.repo, cache, scope=scope)
            self.assertEqual(sum("fetch" in cmd for cmd in calls), 1)
            self.assertEqual(sum("rev-list" in cmd for cmd in calls), 2)
            _git_behind_count(other, cache, scope="plugins/a")
            remote = "https://private.example/two"
            _git_behind_count(other, cache, scope="plugins/a")
        self.assertEqual(sum("fetch" in cmd for cmd in calls), 3)
        self.assertNotIn("private.example", cache.read_text())

    def test_copying_local_manifest_example_preserves_default_servers(self) -> None:
        shutil.copyfile(REPO_ROOT / "manifest.yaml", self.repo / "manifest.yaml")
        defaults = resolve_mcps(load_manifest(self.repo), repo_root=self.repo, plat="linux")
        self.assertTrue(defaults)
        shutil.copyfile(REPO_ROOT / "manifest.local.yaml.example", self.repo / "manifest.local.yaml")
        actual = resolve_mcps(load_manifest(self.repo), repo_root=self.repo, plat="linux")
        self.assertEqual(actual, defaults)
