"""Install/uninstall drift-check hooks across Claude Code and git (dry-run by default)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .manifest import REPO_ROOT, detect_platform, venv_python
from .sync import backup_file


def _claude_hook_command(repo_root: Path, plat: str) -> str:
    py = venv_python(repo_root, plat)
    if plat == "win":
        root = str(repo_root).replace("\\", "/")
        return (
            f'"{py}" -c "import sys; sys.path.insert(0, {root!r}); '
            f'from tooling.__main__ import main; raise SystemExit(main())" doctor --quiet'
        )
    return f'PYTHONPATH="{repo_root}" "{py}" -m tooling doctor --quiet'


def run_hooks(
    action: str,
    repo_root: Path = REPO_ROOT,
    plat: str | None = None,
    home: Path | None = None,
    apply: bool = False,
) -> int:
    plat = plat or detect_platform()
    home = home or Path.home()
    mode = "APPLY" if apply else "DRY-RUN"
    print(f"=== Agent Tooling Hooks ({action}, {mode}) ===")

    # 1. Claude Code SessionStart hook
    claude_settings = home / ".claude" / "settings.json"
    hook_cmd = _claude_hook_command(repo_root, plat)
    data: dict[str, Any] = {}
    if claude_settings.exists() and claude_settings.read_text(encoding="utf-8").strip():
        data = json.loads(claude_settings.read_text(encoding="utf-8"))

    hooks = data.setdefault("hooks", {})
    session_start = hooks.setdefault("SessionStart", [])

    def _is_ours(entry: Any) -> bool:
        if not isinstance(entry, dict):
            return False
        for h in entry.get("hooks") or []:
            if isinstance(h, dict):
                cmd = str(h.get("command", ""))
                if "tooling doctor" in cmd or "tooling.__main__" in cmd:
                    return True
        return False

    if action == "install":
        filtered = [e for e in session_start if not _is_ours(e)]
        filtered.append({"hooks": [{"type": "command", "command": hook_cmd}]})
        hooks["SessionStart"] = filtered
        print(f"[Claude Hook] {'WRITE' if apply else 'PLAN '} SessionStart -> {claude_settings}")
        if apply:
            claude_settings.parent.mkdir(parents=True, exist_ok=True)
            backup_file(claude_settings)
            claude_settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    else:
        filtered = [e for e in session_start if not _is_ours(e)]
        hooks["SessionStart"] = filtered
        print(f"[Claude Hook] {'REMOVE' if apply else 'PLAN  '} SessionStart -> {claude_settings}")
        if apply and claude_settings.exists():
            backup_file(claude_settings)
            claude_settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    # 2. Git post-merge / post-checkout hooks in the tooling repo
    git_hooks_dir = repo_root / ".git" / "hooks"
    if git_hooks_dir.exists():
        for hook_name in ("post-merge", "post-checkout"):
            hp = git_hooks_dir / hook_name
            if action == "install":
                script = (
                    "#!/bin/sh\n"
                    "# agent-tooling drift check\n"
                    f'PYTHONPATH="{repo_root}" "{venv_python(repo_root, plat)}" -m tooling doctor --quiet || true\n'
                )
                print(f"[Git Hook]    {'WRITE' if apply else 'PLAN '} {hp}")
                if apply:
                    hp.write_text(script, encoding="utf-8", newline="\n")
                    os.chmod(hp, 0o755)
            else:
                if hp.exists():
                    print(f"[Git Hook]    {'REMOVE' if apply else 'PLAN  '} {hp}")
                    if apply:
                        hp.unlink()

    return 0
