"""Install/uninstall drift-check hooks across Claude Code and git (dry-run by default)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .manifest import REPO_ROOT, detect_platform, venv_python
from .sync import backup_file


def _shell_path(path: Path) -> str:
    text = str(path)
    for char in ('\\', '"', '$', '`'):
        text = text.replace(char, '\\' + char)
    return f'"{text}"'


def _claude_hook_command(repo_root: Path, plat: str) -> str:
    # Drift is a warning. Claude Code labels any nonzero exit as a failed hook.
    py = venv_python(repo_root, plat)
    if plat == "win":
        # Ignore main()'s status here because `|| true` depends on the Windows shell.
        return (
            f'"{py}" -I -c "import sys; sys.path.insert(0, sys.argv.pop(1)); '
            f'from tooling.__main__ import main; main()" "{repo_root}" doctor --quiet'
        )
    return f'PYTHONPATH={_shell_path(repo_root)} {_shell_path(py)} -P -m tooling doctor --quiet || true'


def _legacy_commands(repo_root: Path, plat: str) -> set[str]:
    """Commands written by earlier versions, so install and uninstall can replace them."""
    py = venv_python(repo_root, plat)
    original = f'"{py}" -m tooling doctor --quiet'
    if plat == "win":
        root = str(repo_root).replace("\\", "/")
        return {
            original,
            f'"{py}" -c "import sys; sys.path.insert(0, {root!r}); '
            f'from tooling.__main__ import main; raise SystemExit(main())" doctor --quiet',
            f'"{py}" -I -c "import sys; sys.path.insert(0, sys.argv.pop(1)); '
            f'from tooling.__main__ import main; raise SystemExit(main())" "{repo_root}" doctor --quiet',
        }
    return {
        original,
        f'PYTHONPATH="{repo_root}" "{py}" -m tooling doctor --quiet',
        f'PYTHONPATH={_shell_path(repo_root)} {_shell_path(py)} -P -m tooling doctor --quiet',
    }


def _without_managed_actions(entries: list[Any], commands: set[str]) -> list[Any]:
    result = []
    for entry in entries:
        actions = entry.get("hooks") if isinstance(entry, dict) else None
        if not isinstance(actions, list) or not actions:
            result.append(entry)
            continue
        kept = [
            item for item in actions
            if not (isinstance(item, dict) and item.get("type") == "command"
                    and item.get("command") in commands)
        ]
        if kept:
            result.append({**entry, "hooks": kept})
    return result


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

    claude_settings = home / ".claude" / "settings.json"
    hook_cmd = _claude_hook_command(repo_root, plat)
    raw = claude_settings.read_text(encoding="utf-8") if claude_settings.exists() else ""
    data = json.loads(raw) if raw.strip() else {}
    hooks = data.setdefault("hooks", {})
    session_start = hooks.get("SessionStart", [])
    filtered = _without_managed_actions(session_start, {hook_cmd} | _legacy_commands(repo_root, plat))
    if action == "install":
        filtered.append({"hooks": [{"type": "command", "command": hook_cmd}]})
    if filtered != session_start:
        print(f"[Claude Hook] {mode} {action} SessionStart -> {claude_settings}")
        if apply:
            hooks["SessionStart"] = filtered
            claude_settings.parent.mkdir(parents=True, exist_ok=True)
            backup_file(claude_settings)
            claude_settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    # Only manage whole files whose contents match a known generated script.
    git_hooks_dir = repo_root / ".git" / "hooks"
    if git_hooks_dir.is_dir():
        header = "#!/bin/sh\n# agent-tooling drift check\n"
        py = venv_python(repo_root, plat)
        old_scripts = [
            header + f'"{py}" -m tooling doctor --quiet || true\n',
            header + f'PYTHONPATH="{repo_root}" "{py}" -m tooling doctor --quiet || true\n',
        ]
        script = header + f'PYTHONPATH={_shell_path(repo_root)} {_shell_path(py)} -P -m tooling doctor --quiet || true\n'
        for name in ("post-merge", "post-checkout"):
            path = git_hooks_dir / name
            if path.is_symlink() or (path.exists() and (
                not path.is_file() or path.read_bytes() not in {text.encode() for text in (script, *old_scripts)}
            )):
                print(f"[Git Hook] SKIP existing custom {name}")
                continue
            if action == "install":
                print(f"[Git Hook] {mode} install {path}")
                if apply:
                    path.write_text(script, encoding="utf-8", newline="\n")
                    path.chmod(0o755)
            elif path.exists():
                print(f"[Git Hook] {mode} remove {path}")
                if apply:
                    path.unlink()
    return 0
