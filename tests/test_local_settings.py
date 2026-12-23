"""Private temporary fixtures for account storage and environment precedence."""
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from servers import google_tokens as tokens
from servers.local_env import load_env_file, resolve_bing_key
from tooling.doctor import _check_auth


class LocalSettingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {
            "GOOGLE_TOKEN_DIR": str(self.root), "BING_WEBMASTER_API_KEY": "",
        }))
        self.creds = Mock()
        self.creds.to_json.return_value = "{}"

    def test_use_the_same_local_settings_as_doctor(self):
        (self.root / ".env").write_text(
            'BING_WEBMASTER_API_KEY=first\nBING_WEBMASTER_API_KEY = "second"\n'
            'GOOGLE_TOKEN_DIR=accounts\n', encoding="utf-8",
        )
        self.assertEqual(resolve_bing_key(self.root), "second")
        self.assertEqual(tokens.token_base_dir(self.root), self.root)
        os.environ.pop("GOOGLE_TOKEN_DIR")
        self.assertEqual(tokens.token_base_dir(self.root), self.root / "accounts")
        env = load_env_file(self.root)
        hint, _ = _check_auth("google_oauth", env, self.root, self.root, "workspace")
        self.assertIn("--client-secrets", hint)
        self.assertIn("--preset workspace", hint)
        path = self.root / "accounts" / "fixture" / "google_token.json"
        path.parent.mkdir(parents=True)
        path.touch()
        self.assertIsNone(_check_auth("google_oauth", env, self.root, self.root)[0])
        self.assertIsNone(_check_auth("env:BING_WEBMASTER_API_KEY", env, self.root)[0])

    def test_client_pin_checks_existing_and_new_logins(self):
        from tooling.auth import run_auth_google

        path = tokens.token_path("fixture")
        path.parent.mkdir()
        path.write_text('{"client_id":"example"}')
        for expected in ("example", "different"):
            issue, _ = _check_auth("google_oauth", {}, self.root, expected_client=expected)
            self.assertEqual(issue is None, expected == "example")
        path.write_text('{"installed":{"client_id":"example"}}')
        with patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_config") as factory:
            self.assertEqual(run_auth_google(client_secrets=str(path), expected_client="different"), 1)
            factory.assert_not_called()
            with patch("servers.google_tokens.save_credentials"):
                self.assertEqual(run_auth_google(client_secrets=str(path), expected_client="example"), 0)
            factory.assert_called_once()

    def test_private_replacement_survives_interrupted_write(self):
        tokens.save_credentials("team", self.creds)
        path = tokens.token_path("team")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.creds.to_json.side_effect = OSError("interrupted")
        with self.assertRaises(OSError):
            tokens.save_credentials("team", self.creds)
        self.assertEqual(path.read_text(encoding="utf-8"), "{}")
        self.assertFalse(list(path.parent.glob(".login-*")))

    def test_refresh_holds_the_account_lock(self):
        tokens.save_credentials("team", self.creds)
        path = tokens.token_path("team")
        self.creds.expired = True
        self.creds.to_json.return_value = '{"updated":true}'

        def verify_lock(_request):
            with self.assertRaises(TimeoutError):
                with tokens._account_lock(path).acquire(timeout=0):
                    self.fail("The account lock was not held")

        self.creds.refresh.side_effect = verify_lock
        with patch.object(tokens.Credentials, "from_authorized_user_file", return_value=self.creds):
            tokens.read_credentials("team")
        self.creds.refresh.assert_called_once()
        self.assertEqual(path.read_text(encoding="utf-8"), '{"updated":true}')

    def test_reject_unknown_or_reserved_folders_before_writing(self):
        for account in ("", ".", "..", "all", "Auto", "group/name", "c:team", "name."):
            with self.subTest(account=account), self.assertRaises(ValueError):
                tokens.save_credentials(account, self.creds)
        self.assertEqual(list(self.root.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "requires unprivileged symlink creation")
    def test_refuse_redirected_account_files(self):
        folder = self.root / "alias"
        folder.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            tokens.save_credentials("alias", self.creds)
        folder.unlink()
        folder.mkdir()
        (folder / "google_token.json").symlink_to(self.root / "other")
        with self.assertRaises(ValueError):
            tokens.save_credentials("alias", self.creds)
        self.assertFalse((self.root / "other").exists())


class BingSetupTests(unittest.TestCase):
    def test_hidden_entry_verifies_before_saving_and_never_replaces(self):
        from tooling.auth import run_auth_bing

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BING_WEBMASTER_API_KEY": ""}), \
                patch("getpass.getpass", return_value="test-value-12345678") as prompt, \
                patch("sys.stdin.isatty", return_value=True), patch("subprocess.run") as git, \
                patch("requests.get") as get:
            folder = Path(tmp)
            path = folder / ".env"
            original = b"BING_WEBMASTER_API_KEY=\r\n# other\r\n"
            path.write_bytes(original)
            git.return_value.returncode = 1
            self.assertEqual(run_auth_bing(folder), 1)
            prompt.assert_not_called()
            git.return_value.returncode = 0
            get.return_value.status_code = 403
            self.assertEqual(run_auth_bing(folder), 1)
            self.assertEqual(path.read_bytes(), original)
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"d": []}
            self.assertEqual(run_auth_bing(folder), 0)
            self.assertEqual(path.read_bytes(), original.replace(b"=", b"=test-value-12345678"))
            self.assertEqual(run_auth_bing(folder), 0)
            self.assertEqual(prompt.call_count, 2)
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
