"""Bootstrap repo-local .venv and install requirements."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .manifest import REPO_ROOT, detect_platform, venv_python


def run_bootstrap(repo_root: Path = REPO_ROOT, plat: str | None = None, upgrade: bool = False) -> int:
    if sys.version_info < (3, 11):
        print(
            f"Error: Python 3.11+ is required (found {sys.version.split()[0]}). "
            "Install Python 3.12+ and re-run.",
            file=sys.stderr,
        )
        return 1

    plat = plat or detect_platform()
    venv_dir = repo_root / ".venv"
    py = venv_python(repo_root, plat)

    if not py.exists():
        print(f"Creating venv at {venv_dir} ...")
        r = subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=False)
        if r.returncode != 0:
            if plat in ("linux", "wsl"):
                print("Hint: on Debian/Ubuntu, you may need `sudo apt install python3-venv`.", file=sys.stderr)
            return r.returncode

    req = repo_root / "requirements.txt"
    cmd = [str(py), "-m", "pip", "install", "-r", str(req)]
    if upgrade:
        cmd.append("--upgrade")
    print(f"Installing dependencies from {req.name} ...")
    r = subprocess.run(cmd, check=False)
    if r.returncode != 0:
        return r.returncode

    env_example = repo_root / ".env.example"
    env_file = repo_root / ".env"
    if env_example.exists() and not env_file.exists():
        env_file.write_text(env_example.read_text(encoding="utf-8"), encoding="utf-8")
        if plat != "win":
            os.chmod(env_file, 0o600)
        print(f"Created {env_file} from .env.example (fill in secrets).")

    print("Bootstrap complete.")
    return 0
