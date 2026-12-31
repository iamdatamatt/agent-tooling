"""Review upstream skills, lock selected content and stage verified local copies."""
from __future__ import annotations

from contextlib import nullcontext
import difflib
import hashlib
import io
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone

from filelock import FileLock
import yaml

from servers.local_env import is_reserved_name

from .manifest import default_skill_targets, detect_platform, load_manifest, parse_yaml


def require(condition, message):
    if not condition:
        raise ValueError(message)


def valid_name(value):
    return isinstance(value, str) and re.fullmatch("[a-z0-9][a-z0-9_-]*", value) and not is_reserved_name(value)


def read(path):
    data = parse_yaml(path.read_text(encoding="utf-8"), path.name)
    require(isinstance(data, dict), f"Expected a mapping in {path}")
    return data


def write(path, data):
    tmp = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with tmp:
            yaml.safe_dump(data, tmp, sort_keys=False)
        Path(tmp.name).replace(path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def registry(manifest, updating=False, source=None):
    require(manifest.get("skill_registry"), "Set skill_registry in manifest.local.yaml first.")
    path = Path(manifest["skill_registry"]).expanduser()
    lock = path.with_suffix(".lock.yaml")
    require(path != lock and path.is_absolute(), "Use an absolute path to skills.yaml")
    specs = read(path)
    pins = read(lock) if lock.exists() else {}
    require(specs and pins.keys() <= specs.keys(), "Empty registry or orphaned lock entries")
    seen = set()
    for key, spec in specs.items():
        require(valid_name(key) and isinstance(spec, dict) and set(spec) - {"directory"} == {"github", "include"},
                f"Expected github and include for {key}")
        require(re.fullmatch(r"[\w-]+/[\w.-]+", str(spec["github"]), re.ASCII)
                and spec["github"].split("/")[1] not in (".", ".."), "Invalid GitHub repository")
        directory = spec.get("directory", "skills")
        require(isinstance(directory, str) and all(valid_name(n) for n in directory.split("/")),
                "Invalid skills directory")
        names = spec["include"]
        require(names == ["*"] or (isinstance(names, list) and names and all(map(valid_name, names))),
                "Use a skill list or ['*']")
        pin = pins.get(key, {})
        # A source moved to another repository or directory is reviewed again like a new one.
        # Other moved sources keep their old lock entry until their own update.
        moved = isinstance(pin, dict) and (
            pin.get("github"), pin.get("directory", "skills")) != (spec["github"], directory)
        if updating and moved and source in (None, key):
            pins.pop(key, None)
        if updating and key not in pins:
            continue
        require(isinstance(pin, dict) and (updating or not moved)
                and re.fullmatch("[a-f0-9]{40}", str(pin.get("revision", ""))),
                f"Missing or invalid lock for {key}. Run skills update {key}.")
        hashes = pin.get("hashes")
        require(isinstance(hashes, dict) and hashes and all(valid_name(n) and
                re.fullmatch("[a-f0-9]{64}", str(h)) for n, h in hashes.items()), f"Invalid hashes for {key}")
        require(not seen.intersection(hashes), "Duplicate skill names in lock")
        seen.update(hashes)
        require(updating or names == ["*"] or set(names) == set(hashes), f"Selection drift for {key}")
    return specs, pins, lock


def linked(path):
    return path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def fingerprint(folder):
    digest = hashlib.sha256()
    for item in [folder, *sorted(folder.rglob("*"), key=lambda p: p.as_posix())]:
        require(not linked(item), f"Unexpected link {item}")
        if item.is_dir():
            continue
        require(item.is_file(), f"Unexpected file type {item}")
        digest.update(item.relative_to(folder).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(item.read_bytes()).digest())
    return digest.hexdigest()


def inventory(root):
    require(root.is_dir() and not linked(root), f"Invalid installation {root}")
    result = {}
    for folder in sorted(root.iterdir()):
        require(valid_name(folder.name) and (folder / "SKILL.md").is_file(), f"Unexpected entry {folder}")
        result[folder.name] = fingerprint(folder)
    require(result, "No skills found")
    return result


def fetch(repo, revision, work, directory):
    def git(*args):
        return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=work, check=True, capture_output=True,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=90).stdout

    git("init", "-q")
    git("fetch", "-q", "--depth=1", "--no-tags", f"https://github.com/{repo}.git", revision or "HEAD")
    commit = git("rev-parse", "FETCH_HEAD^{commit}").decode().strip()
    require(not revision or commit == revision, "Revision mismatch")
    return commit, git("archive", "--format=tar", commit, "--", directory)


def stage(spec, revision, work):
    directory = spec.get("directory", "skills")
    commit, archive = fetch(spec["github"], revision, work, directory)
    names = spec["include"]
    root = work / "selected"
    root.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
        for entry in tar:
            if entry.isdir():
                continue
            require(entry.name.startswith(directory + "/"), "Unexpected archive prefix")
            parts = ["skills", *entry.name[len(directory) + 1:].split("/")]
            if len(parts) < 3 or (names != ["*"] and parts[1] not in names):
                continue
            require(entry.isfile() and parts[0] == "skills" and valid_name(parts[1])
                    and all(p not in ("", ".", "..") and not set(p).intersection("\\:")
                            and p == p.rstrip(" .") and not is_reserved_name(p) for p in parts),
                    f"Unsafe skill entry {entry.name}")
            dst = root.joinpath(*parts[1:])
            dst.parent.mkdir(parents=True, exist_ok=True)
            with dst.open("xb") as out:
                out.write(tar.extractfile(entry).read())
            if os.name != "nt":
                dst.chmod(entry.mode & 0o755)
    hashes = inventory(root)
    require(names == ["*"] or set(names) == set(hashes), "Selected skills missing upstream")
    pin = dict(github=spec["github"], revision=commit, hashes=hashes)
    if directory != "skills":
        pin["directory"] = directory
    return root, pin


def base(home):
    return home / ".local/share/agent-tooling/registry"


# A leading dot cannot occur in a registry source name or its receipt.
REPORT = ".check-report.yaml"


def report_issue(manifest, home):
    if not manifest.get("skill_registry"):
        return None
    report = base(home) / REPORT
    if not report.exists():
        report = base(home) / "report.yaml"
        if not report.exists():
            return None
    data = read(report)
    if "checked" not in data:  # A receipt for a source called report.
        return None
    if datetime.now(timezone.utc).timestamp() - report.stat().st_mtime > 9 * 86400:
        return "Skill check overdue. Run skills check --report."
    pins = {k: v["revision"] for k, v in registry(manifest)[1].items()}
    if "pending" in data:
        require(isinstance(data["pending"], list) and all(valid_name(k) for k in data["pending"])
                and isinstance(data.get("pins"), dict), "Invalid skill report. Run skills check --report.")
        pending = [key for key in data["pending"] if key in pins and pins[key] == data["pins"].get(key)]
        if pending:
            return f"Upstream skill updates available for {', '.join(pending)}. Review with skills diff."
    elif data.get("updates"):
        if data.get("pins") == pins:
            return "Upstream skill updates available. Review with skills diff."
        return "Skill pins changed since the last update report. Run skills check --report."
    return None


def sources(manifest, home):
    if not manifest.get("skill_registry"):
        return {}
    _, pins, _ = registry(manifest)
    result = {}
    for key, pin in pins.items():
        path = base(home) / key
        require(inventory(path) == pin["hashes"], f"{key} content drift. Review and run skills install.")
        result[key] = dict(path=path, repo_root=None, targets=[home / ".agents/skills", home / ".claude/skills"],
                           hermes_external_dir=True, locked=True)
    return result


def install(root, selected, pin, apply):
    receipt = root.with_suffix(".yaml")
    if os.path.lexists(root):
        previous = inventory(root)
        require(receipt.exists() and previous == read(receipt).get("hashes"),
                f"Unmanaged or modified files in {root}. Back up and move aside first.")
        if previous == pin["hashes"]:
            return "current"
        require(previous.keys() <= pin["hashes"].keys(), "Review removed skills and retire their links first")
    if apply:
        original = selected.parent / "previous"
        if root.exists():
            root.rename(original)
        try:
            selected.rename(root)
            write(receipt, pin)
        except OSError:
            if root.exists():
                root.rename(selected)
            if original.exists():
                original.rename(root)
            raise
    return "installed" if apply else "would install"


def install_pin(manifest, home, key, spec, pin, apply):
    root = base(home) / key
    if apply:
        root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent if apply else None) as tmp:
        selected, candidate = stage(spec, pin["revision"], Path(tmp))
        require(candidate == pin, f"Hash mismatch for {key}")
        with FileLock(str(root) + ".lck", timeout=10) if apply else nullcontext():
            specs, pins, _ = registry(manifest)
            require(specs.get(key) == spec and pins.get(key) == pin, "Skill lock changed during install")
            return install(root, selected, pin, apply)


def show_diff(old, new):
    def files(root):
        return {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file()}

    left, right = files(old), files(new)
    for name in sorted(left.keys() | right.keys()):
        a = left[name].read_bytes() if name in left else b""
        b = right[name].read_bytes() if name in right else b""
        if a != b:
            print(name)
            if b"\0" not in a + b:
                print("".join(difflib.unified_diff(a.decode(errors="replace").splitlines(True),
                                                 b.decode(errors="replace").splitlines(True))), end="")


def overlaps(home, plat, pins):
    for key, pin in pins.items():
        for name in pin["hashes"]:
            for target in [*default_skill_targets(plat), ".gemini/config/skills"]:
                path = home / target / name
                if os.path.lexists(path) and path.resolve() != (base(home) / key / name).resolve():
                    yield f"other direct copy: {path}"
    expected = {n: h for pin in pins.values() for n, h in pin["hashes"].items()}
    for app in (".codex", ".claude"):
        for group in (home / app / "plugins/cache").glob("*/*/*/skills"):
            common = [p for p in group.iterdir() if p.name in expected and (p / "SKILL.md").exists()]
            if common:
                changed = [p.name for p in common if fingerprint(p) != expected[p.name]]
                yield f"plugin cache (activation unknown) {group}: {len(common)} overlap, {len(changed)} differ"


def run(args):
    manifest = load_manifest(args.repo_root)
    home = args.home or Path.home()
    if args.report:
        require(args.action == "check" and not args.source, "Use skills check --report")
        report = base(home) / REPORT
        require(not report.is_symlink() and manifest.get("preflight", {}).get("report") != "shared",
                "Run skills check --report on the host that owns this shared report.")
        base(home).mkdir(parents=True, exist_ok=True)
        with FileLock(str(report) + ".lck", timeout=10):
            return _run(args, manifest, home)
    return _run(args, manifest, home)


def _run(args, manifest, home):
    action = args.action
    require(not args.apply or action in ("install", "update"), "Only install and update accept --apply")
    require(not args.revision or (action in ("update", "diff") and args.source
            and re.fullmatch("[a-f0-9]{40}", args.revision)), "Specify one source and a full commit SHA")
    require(action != "update" or not args.apply or args.revision, "Review first, then specify --revision")
    specs, pins, lock = registry(manifest, updating=action in ("update", "diff"), source=args.source)
    require(not args.source or args.source in specs, "Unknown source")
    messages = []
    pending = []
    changed = False
    if action == "status":
        for message in overlaps(home, args.platform or detect_platform(), pins):
            print(message)
    for key in [args.source] if args.source else specs:
        spec, pin = specs[key], pins.get(key, {})
        root = base(home) / key
        if action == "status":
            ok = root.exists() and inventory(root) == pin["hashes"]
            print(key, pin["revision"], len(pin["hashes"]), "current" if ok else "missing or modified")
            changed |= not ok
            continue
        if action == "install":
            print(key, install_pin(manifest, home, key, spec, pin, args.apply))
            continue
        with tempfile.TemporaryDirectory() as tmp:
            selected, candidate = stage(spec, args.revision, Path(tmp))
            old, new = pin.get("hashes", {}), candidate["hashes"]
            delta = sorted(n for n in old.keys() | new.keys() if old.get(n) != new.get(n))
            if delta:
                pending.append(key)
                changed = True
            messages.append(f"{key} {candidate['revision']} " + (", ".join(delta) or "selected skills unchanged"))
            print(messages[-1])
            if action == "diff":
                previous = Path(tmp) / "empty"
                if pin:
                    previous.mkdir()
                    previous, verified = stage(dict(spec, include=list(old)), pin["revision"], previous)
                    require(verified == pin, "Locked source mismatch")
                show_diff(previous, selected)
            if action == "update" and args.apply:
                # Stage outside the lock, then re-read all pins before committing.
                # Writers of different sources keep each other's reviewed updates.
                with FileLock(str(lock) + ".lck", timeout=60, mode=0o600):
                    latest, current, _ = registry(manifest, updating=True, source=key)
                    require(latest.get(key) == spec and current.get(key) == pins.get(key),
                            "Skill source or revision changed. Review again before updating.")
                    require(not any(set(new).intersection(p["hashes"]) for k, p in current.items() if k != key),
                            "Duplicate skill name across sources")
                    current[key] = candidate
                    write(lock, current)
    if args.report:
        require(registry(manifest)[:2] == (specs, pins), "Skill lock changed during check")
        write(base(home) / REPORT, dict(checked=datetime.now(timezone.utc).isoformat(),
                                        updates=changed, pending=pending, pins={k: v["revision"] for k, v in pins.items()},
                                        results=messages))
    return int(changed and action in ("status", "check"))
