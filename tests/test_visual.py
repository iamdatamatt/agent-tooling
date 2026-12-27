"""Cross-platform launcher and manifest checks, using synthetic data only."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from tooling import visual
from tooling.doctor import _read_harness_servers
from tooling.manifest import REPO_ROOT, load_manifest, resolve_mcps
from tooling.sync import harness_paths, sync_mcp_file


class VisualTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.work = self.root / "visual"
        for entry in (visual.MCP, visual.PLAYWRIGHT, "audit.mjs", "safe-env.cjs"):
            file = self.work / entry
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        shutil.copyfile(REPO_ROOT / "visual/env-keys.json", self.work / "env-keys.json")
        self.enterContext(patch.object(visual, "REPO_ROOT", self.root))
        self.win_temp = self.root / "win-temp"
        self.win_temp.mkdir()
        self.real_windows_temp = visual._windows_temp
        self.windows_temp = self.enterContext(
            patch.object(visual, "_windows_temp", return_value=str(self.win_temp))
        )

    def test_sync_browser_modes_all_clients(self) -> None:
        shutil.copyfile(REPO_ROOT / "manifest.yaml", self.root / "manifest.yaml")
        manifest = load_manifest(self.root)
        for plat in ("mac", "win", "wsl", "linux"):
            specs = resolve_mcps(manifest, self.root, plat)
            desired = {name: specs[name] for name in ("playwright", "playwright-chrome")}
            paths = harness_paths(self.root / plat, plat)
            for name, file in paths.items():
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("" if name == "codex" else "{}", encoding="utf-8")
                sync_mcp_file(name.title(), file, desired, {}, False, True)
                config, _ = _read_harness_servers(name, file)
                for server, mode in (("playwright", "isolated"), ("playwright-chrome", "chrome")):
                    entry = config[server]
                    self.assertEqual(entry["args"], [str(self.root / "tooling/visual.py"), "--mcp", mode])
                    self.assertNotIn("env", entry)

    @patch("tooling.visual.shutil.which", side_effect=lambda exe: exe)
    @patch("tooling.visual.subprocess.run")
    def test_isolated_private_temp_directory(self, run, _which) -> None:
        run.return_value.returncode = 0
        with patch.dict(os.environ, {"EXAMPLE_SECRET": "fixture", "NODE_OPTIONS": "fixture", "PLAYWRIGHT_MCP_CDP_ENDPOINT": "fixture"}):
            self.assertEqual(visual._mcp(self.root, "wsl", "isolated", "Default"), 0)
        args = run.call_args.args[0]
        kwargs = run.call_args.kwargs
        self.assertEqual(args[0], "node")
        self.assertIn("--isolated", args)
        self.assertIn("--headless", args)
        self.assertIn("--no-webmcp", args)
        self.assertIn("--ignore-roots", args)
        self.assertNotIn("--extension", args)
        self.assertNotIn("NODE_OPTIONS", kwargs["env"])
        self.assertNotIn("EXAMPLE_SECRET", kwargs["env"])
        self.assertNotIn("PLAYWRIGHT_MCP_CDP_ENDPOINT", kwargs["env"])
        self.assertEqual(args[args.index("--output-dir") + 1], str(Path(kwargs["cwd"]).resolve()))
        self.assertFalse(Path(kwargs["cwd"]).exists())

    @patch("tooling.visual.shutil.which", side_effect=lambda exe: exe)
    @patch("tooling.visual.subprocess.check_output", return_value="converted\r\n")
    @patch("tooling.visual.subprocess.run")
    def test_manual_extension(self, run, convert, _which) -> None:
        for plat in ("mac", "linux", "win", "wsl"):
            run.return_value.returncode = 0
            with patch.dict(os.environ, {"PLAYWRIGHT_MCP_EXTENSION_TOKEN": "fixture"}):
                self.assertEqual(visual._mcp(self.root, plat, "chrome", "Profile 1"), 0)
            args = run.call_args.args[0]
            self.assertEqual(args[0], "node.exe" if plat == "wsl" else "node")
            self.assertIn("--extension", args)
            self.assertNotIn("--auto", args)
            if plat != "wsl":
                self.assertEqual(args[2], str(self.work / "safe-env.cjs"))
            self.assertIn("Profile 1", args)
            self.assertNotIn("--resume-session", args)
            self.assertNotIn("--close-tabs-on-disconnect", args)
            self.assertNotIn("PLAYWRIGHT_MCP_EXTENSION_TOKEN", run.call_args.kwargs["env"])
        self.assertEqual(convert.call_count, 3)
        with self.assertRaises(RuntimeError):
            visual._mcp(self.root, "wsl", "chrome", "../Profile 1")

    @patch("tooling.visual.shutil.which", side_effect=lambda exe: exe)
    @patch("tooling.visual.subprocess.check_output", side_effect=lambda args, **kw: "WIN:" + args[-1])
    @patch("tooling.visual.subprocess.run")
    def test_explicit_auto_preload_windows_and_wsl(self, run, *_args) -> None:
        run.return_value.returncode = 0
        (self.work / "auto-env.cjs").touch()
        plan = ["demo.json", "--out", "demo-output", "--chrome", "--auto"]
        for plat in ("win", "wsl"):
            for argv in (plan, ["--mcp", "chrome", "--auto"]):
                with (
                    self.subTest(plat=plat, argv=argv),
                    patch("tooling.visual.detect_platform", return_value=plat),
                    patch.dict(os.environ, {"PLAYWRIGHT_MCP_EXTENSION_TOKEN": "fixture"}),
                ):
                    self.assertEqual(visual.main(argv), 0)
                    args = run.call_args.args[0]
                    prefix = "WIN:" if plat == "wsl" else ""
                    self.assertEqual(args[0], "node.exe" if plat == "wsl" else "node")
                    self.assertEqual(args[1:3], ["--require", prefix + str(self.work / "auto-env.cjs")])
                    self.assertNotIn("PLAYWRIGHT_MCP_EXTENSION_TOKEN", run.call_args.kwargs["env"])
                    self.assertNotIn("fixture", args)
                    if argv == plan:
                        self.assertEqual(args[-2:], ["--chrome", "--auto"])
                    else:
                        self.assertIn("--extension", args)
                        self.assertNotIn("--auto", args)
                        self.assertNotIn("--close-tabs-on-disconnect", args)

    @patch("tooling.visual.subprocess.run")
    def test_auto_requires_explicit_windows_chrome_and_preload(self, run) -> None:
        plan = ["demo.json", "--out", "demo-output"]
        for plat, argv in [
            ("linux", [*plan, "--chrome", "--auto"]),
            ("mac", ["--mcp", "chrome", "--auto"]),
            ("wsl", [*plan, "--auto"]),
            ("win", ["--mcp", "isolated", "--auto"]),
            ("win", ["--mcp", "chrome", "--aut"]),
            ("wsl", ["install", "--auto"]),
        ]:
            with self.subTest(plat=plat, argv=argv), patch("tooling.visual.detect_platform", return_value=plat):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                    visual.main(argv)
                self.assertEqual(error.exception.code, 2)
        with patch("tooling.visual.detect_platform", return_value="win"), redirect_stderr(StringIO()):
            self.assertEqual(visual.main(["--mcp", "chrome", "--auto"]), 1)
        run.assert_not_called()

    @patch("tooling.visual.detect_platform", return_value="wsl")
    @patch("tooling.visual.shutil.which", side_effect=lambda exe: exe)
    @patch("tooling.visual.subprocess.check_output", side_effect=lambda args, **kw: "WIN:" + args[-1])
    @patch("tooling.visual.subprocess.run")
    def test_recording_cli_converts_wsl_paths_only_in_chrome_mode(self, run, convert, *_args) -> None:
        run.return_value.returncode = 0
        plan = self.root / "demo plan.json"
        out = self.root / "demo output"
        self.assertEqual(visual.main([str(plan), "--out", str(out)]), 0)
        self.assertEqual(run.call_args.args[0][-3:], [str(plan), "--out", str(out)])
        convert.assert_not_called()
        self.assertEqual(visual.main([str(plan), "--out", str(out), "--chrome"]), 0)
        args = run.call_args.args[0]
        self.assertEqual(args[0], "node.exe")
        self.assertEqual(args[-4:], ["WIN:" + str(plan), "--out", "WIN:" + str(out), "--chrome"])
        self.assertEqual(convert.call_count, 4)

    @patch("tooling.visual.shutil.which", side_effect=lambda exe: exe)
    @patch("tooling.visual.subprocess.check_output", return_value="converted")
    @patch("tooling.visual.subprocess.run")
    def test_install_for_both_revisions_and_windows_ffmpeg(self, run, *_args) -> None:
        run.return_value.stdout = "22"
        visual._install(self.root, "wsl")
        calls = [call.args[0] for call in run.call_args_list]
        self.assertIn("--ignore-scripts", calls[1])
        self.assertIn("install", calls[2])
        self.assertIn("install-browser", calls[3])
        self.assertEqual(calls[-1], ["node.exe", "converted", "install", "ffmpeg"])

    @patch("tooling.visual.detect_platform", return_value="wsl")
    @patch("tooling.visual.shutil.which", side_effect=lambda exe: exe)
    @patch("tooling.visual.subprocess.check_output", side_effect=lambda args, **kw: args[-1])
    @patch("tooling.visual.subprocess.run")
    def test_windows_node_starts_in_private_windows_directory(self, run, *_args) -> None:
        run.return_value.returncode = 0
        for argv in (["--mcp", "chrome"], ["demo.json", "--out", "demo-output", "--chrome"]):
            with self.subTest(argv=argv):
                self.assertEqual(visual.main(argv), 0)
                self.assertEqual(run.call_args.args[0][0], "node.exe")
                cwd = Path(run.call_args.kwargs["cwd"])
                self.assertEqual(cwd.parent, self.win_temp)
                self.assertFalse(cwd.exists())
        self.windows_temp.reset_mock()
        self.assertEqual(visual.main(["--mcp", "isolated"]), 0)
        self.windows_temp.assert_not_called()

    @patch("tooling.visual.shutil.which", side_effect=lambda exe: exe)
    @patch("tooling.visual.subprocess.check_output", side_effect=["C:\\Temp\r\n", "/mnt/c/Temp\n"])
    def test_windows_temp_lookup_leaves_mcp_stdin_alone(self, output, _which) -> None:
        self.assertEqual(self.real_windows_temp(), "/mnt/c/Temp")
        self.assertEqual(output.call_args_list[0].kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(output.call_args.args[0], ["wslpath", "-u", "C:\\Temp"])

    @patch("tooling.visual.shutil.which", return_value=None)
    def test_errors_do_not_print_inputs(self, _which) -> None:
        errors = StringIO()
        with redirect_stderr(errors):
            self.assertEqual(visual.main(["private.json", "--out", "private-directory"]), 1)
        self.assertNotIn("private", errors.getvalue())
        self.assertIn("Node.js", errors.getvalue())

    @patch("tooling.visual.shutil.which", side_effect=lambda exe: "node" if exe == "node" else None)
    def test_doctor_missing_windows_node_and_stale_install(self, _which) -> None:
        (self.work / "package.json").write_text('{"dependencies":{"playwright":"1.0"}}')
        version = self.work / "node_modules/playwright/package.json"
        version.write_text('{"version":"0.9"}')
        issues = visual.visual_issues(self.root, "wsl", {"chrome", "isolated"}, probe=False)
        self.assertEqual(len(issues), 2)
        self.assertIn(visual.INSTALL, issues[0])
        self.assertIn("node.exe", issues[1])
        version.write_text('{"version":"1.0"}')
        self.assertEqual(visual.visual_issues(self.root, "wsl", {"isolated"}, probe=False), [])

    @unittest.skipUnless(shutil.which("node"), "Node.js is optional for Python-only test environments")
    def test_preload_drops_inherited_tokens_and_validates_exclusions(self) -> None:
        preload = self.work / "safe-env.cjs"
        shutil.copyfile(REPO_ROOT / "visual/safe-env.cjs", preload)
        blocked = self.work / "blocked-origins.txt"
        blocked.write_text("https://example.org\nhttp://localhost:8080\n")
        entry = self.work / visual.MCP
        entry.write_text(
            "console.log(JSON.stringify([process.env.PLAYWRIGHT_MCP_BLOCKED_ORIGINS,"
            "process.env.PLAYWRIGHT_MCP_EXTENSION_TOKEN,process.env.EXAMPLE_SECRET]))"
        )
        cmd = ["node", "--require", str(preload), str(entry)]
        env = {**os.environ, "PLAYWRIGHT_MCP_EXTENSION_TOKEN": "fixture", "EXAMPLE_SECRET": "fixture"}
        data = subprocess.check_output(cmd, env=env, text=True)
        self.assertEqual(json.loads(data), ["https://example.org;http://localhost:8080", None, None])
        blocked.write_text("https://example.org/invalid")
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("example.org", result.stderr)


@unittest.skipUnless(os.getenv("RUN_VISUAL_SMOKE") == "1", "Install visual tools to enable browser smoke")
class VisualSmokeTests(unittest.IsolatedAsyncioTestCase):
    async def test_isolated_image_and_click(self) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def respond(reader, writer):
            try:
                await reader.readuntil(b"\r\n\r\n")
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n"
                    b"<!doctype html><title>Demo</title>"
                    b'<button style="width:100px;height:80px" onclick="this.innerText=&quot;click-confirmed-fixture&quot;">Press</button>'
                )
                await writer.drain()
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            finally:
                writer.close()

        params = StdioServerParameters(
            command=sys.executable, args=[str(REPO_ROOT / "tooling/visual.py"), "--mcp", "isolated"]
        )
        async with asyncio.timeout(60), await asyncio.start_server(respond, "127.0.0.1", 0) as http:
            url = f"http://127.0.0.1:{http.sockets[0].getsockname()[1]}/"
            async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
                await client.initialize()
                labels = iter(["Press", "click-confirmed-fixture"])
                for name, args in [
                    ("browser_navigate", {"url": url}),
                    ("browser_snapshot", {}),
                    ("browser_take_screenshot", {}),
                    ("browser_mouse_click_xy", {"x": 20, "y": 20}),
                    ("browser_snapshot", {}),
                ]:
                    result = await client.call_tool(name, args)
                    self.assertFalse(result.is_error, name)
                    if name == "browser_take_screenshot":
                        self.assertTrue(any(item.type == "image" and item.data for item in result.content))
                    if name == "browser_snapshot":
                        label = next(labels)
                        self.assertTrue(any(
                            item.type == "text" and f'button "{label}"' in item.text for item in result.content
                        ), label)
