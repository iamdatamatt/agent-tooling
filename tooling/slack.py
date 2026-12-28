"""Interactive Slack user authorization with a short-lived loopback listener."""
import base64
import getpass
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import warnings
import webbrowser

from servers.slack_credentials import PRIVATE, PUBLIC, exchange, identity, lock, save, token_path


def authorize(client_id, scopes, verifier):
    state = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    codes = []

    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, *args):
            pass  # Never log the authorization code.

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if (url.path != "/callback" or query.get("state") != [state]
                    or self.headers.get("Host") != host):
                self.send_error(400)
                return
            codes.append(query.get("code", [""])[0])
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"Return to the terminal to check Slack authorization.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        host = f"127.0.0.1:{server.server_port}"
        redirect = f"http://{host}/callback"
        params = dict(response_type="code", client_id=client_id, scope=" ".join(sorted(scopes)),
                      redirect_uri=redirect, state=state, code_challenge=challenge,
                      code_challenge_method="S256")
        url = "https://slack.com/oauth/v2_user/authorize?" + urlencode(params)
        if not webbrowser.open(url):
            print("Open this private sign-in link locally. Do not share it.\n" + url)
        end = time.monotonic() + 300
        server.timeout = 1
        while not codes and time.monotonic() < end:
            server.handle_request()
    if not codes or not codes[0]:
        raise ValueError("Authorization cancelled.")
    return codes[0], redirect


def run_auth_slack(private=False):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("Run Slack sign-in in an interactive terminal.", file=sys.stderr)
        return 1
    try:
        path = token_path()
        with lock(path):
            previous = path.read_bytes() if path.exists() else None
        client_id = input("Slack app client ID: ").strip()
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            secret = getpass.getpass("Slack app client secret: ").strip()
        if not client_id or not secret:
            raise ValueError()
        scopes = PUBLIC | PRIVATE if private else PUBLIC
        verifier = secrets.token_urlsafe(48)
        code, redirect = authorize(client_id, scopes, verifier)
        grant = exchange(dict(client_id=client_id, client_secret=secret), scopes,
                         grant_type="authorization_code", code=code,
                         redirect_uri=redirect, code_verifier=verifier)
        if previous and identity(json.loads(previous)) != identity(grant):
            print("App, workspace or user changed. Review and remove the old grant before switching.")
            return 1
        print(f"Workspace {grant['team']}, user {grant['user']}. Scopes: {', '.join(sorted(scopes))}")
        if input("Save this Slack connection? [y/N] ").strip().lower() != "y":
            return 1
        with lock(path):
            if previous != (path.read_bytes() if path.exists() else None):
                print("Slack credentials changed during sign-in. Retry.")
                return 1
            save(path, grant)
    except (Exception, KeyboardInterrupt):
        print("Slack sign-in failed. Check the app credentials, redirect URL and user scopes.", file=sys.stderr)
        return 1
    print("Slack connected. Restart clients after syncing.")
    return 0
