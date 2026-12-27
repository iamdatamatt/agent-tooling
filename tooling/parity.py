"""Check local discovery independently of the configured skill links."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import Future
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import tomllib

import tomlkit

from .manifest import discover_skills
from .skills import read, require
from .sync import read_file, replace_file


def policy(manifest):
    if not manifest.get("parity_file"):
        return {}
    data = read(Path(manifest["parity_file"]).expanduser())
    cfg = data.get("parity")
    require(isinstance(cfg, dict), "Invalid parity settings")
    for key in ("retired_codex", "retired_claude", "prefer_local", "clients", "windows_clients", "retired_hermes_prefixes"):
        values = cfg.get(key, [])
        require(isinstance(values, list) and all(isinstance(x, str) and x for x in values),
                f"Expected a list for {key}")
    disabled = manifest.get("disabled_clients", [])
    if disabled:
        cfg["disabled_clients"] = disabled
        for key in ("clients", "windows_clients"):
            cfg[key] = [c for c in cfg.get(key, []) if c.split("/")[0] not in disabled]
        if "agy" in disabled:
            cfg["windows_agy_manifest"] = False
        if "hermes" in disabled:
            cfg["retired_hermes_prefixes"] = []
    return cfg


def expected(sources):
    result = {}
    for source in sources.values():
        for name, folder in discover_skills(source):
            require(name not in result, f"Duplicate managed skill {name}")
            result[name] = folder.resolve()
    return result


def plugin_rules(home, paths, cfg, sources, apply=False):
    """Only disable explicitly retired plugins or exact plugin files with a locked replacement."""
    if not cfg:
        return []
    codex = paths["codex"]
    original, raw = read_file(codex)
    doc = tomlkit.parse(raw)
    changes = []
    for name in cfg.get("retired_codex", []):
        item = doc.get("plugins", {}).get(name)
        if item is not None and item.get("enabled", True):
            item["enabled"] = False
            changes.append(f"disable redundant Codex plugin {name}")

    locked = expected({k: s for k, s in sources.items() if s.get("locked")})
    cache = codex.parent / "plugins/cache"
    for folder in sorted(cache.glob("*/*/*/skills")):
        plugin = folder.parents[1].name + "@" + folder.parents[2].name
        if plugin not in cfg.get("prefer_local", []):
            continue
        for entry in sorted(folder.glob("*/SKILL.md")):
            if entry.parent.name not in locked:
                continue
            table = doc.setdefault("skills", tomlkit.table())
            rules = table.setdefault("config", tomlkit.aot())
            matches = [r for r in rules if r.get("path") == str(entry) or r.get("name") == entry.parent.name]
            if matches and matches[-1].get("enabled") is False:
                continue
            if matches and matches[-1].get("path") == str(entry):
                matches[-1]["enabled"] = False
            else:
                rules.append(tomlkit.item({"path": str(entry), "enabled": False}))
            changes.append(f"prefer local {entry.parent.name} over {plugin}")
    if changes and apply:
        result = tomlkit.dumps(doc)
        tomllib.loads(result)
        replace_file(codex, original, result)
    if os.name == "nt" and cfg.get("windows_agy_manifest") is True:
        changes.extend(agy_manifest(home, sources, apply))
    return changes


def issues(home, paths, cfg, sources):
    if not cfg:
        return []
    problems = plugin_rules(home, paths, cfg, sources)
    managed = expected(sources)
    claude = paths["claude"].parent
    if paths["claude"] == home / ".claude.json":
        claude = home / ".claude"
    settings = claude / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8-sig")) if settings.exists() else {}
    enabled = data.get("enabledPlugins", {})
    for plugin in cfg.get("retired_claude", []):
        if enabled.get(plugin):
            problems.append(f"Claude plugin re-enabled: {plugin}")
    for alias in cfg.get("retired_hermes_prefixes", []):
        require(isinstance(alias, str) and alias.isascii() and alias.replace("-", "").isalnum(),
                "Invalid retired alias prefix")
        base = paths["hermes"].parent
        for skills in [base / "skills", *(base / "profiles").glob("*/skills")]:
            if not skills.is_dir():
                continue
            copies = [p.parent.name for p in skills.glob(f"*/{alias}*/SKILL.md")
                      if p.parent.name.removeprefix(alias) in managed]
            if copies:
                problems.append(f"Hermes {skills.parent.name}: {len(copies)} retired {alias} skill copies")
    codex = tomllib.loads(read_file(paths["codex"])[1])
    rules = codex.get("skills", {}).get("config", [])
    disabled_paths = {rule["path"]: rule.get("enabled") is False for rule in rules if "path" in rule}
    for app, directory, active in [
        ("Codex", paths["codex"].parent, {k for k, v in codex.get("plugins", {}).items() if v.get("enabled")}),
        ("Claude", claude, {k for k, v in enabled.items() if v}),
    ]:
        for folder in (directory / "plugins/cache").glob("*/*/*/skills"):
            plugin = folder.parents[1].name + "@" + folder.parents[2].name
            if plugin not in active:
                continue
            # A preference alone does not disable an unlocked duplicate.
            common = sorted(p.parent.name for p in folder.glob("*/SKILL.md")
                            if p.parent.name in managed and not (app == "Codex" and disabled_paths.get(str(p))))
            if common:
                problems.append(f"{app} enabled plugin {plugin} has cached overlap: {', '.join(common)}")
    for rule in rules:
        if rule.get("enabled") is False and rule.get("name") in managed:
            problems.append(f"Managed skill disabled by name: {rule['name']}")
    for directory in [home / ".agents/skills", paths["codex"].parent / "skills", claude / "skills",
                      home / ".gemini/config/skills", home / ".gemini/antigravity/skills",
                      home / ".gemini/antigravity-cli/skills"]:
        if "agy" in cfg.get("disabled_clients", []) and directory.is_relative_to(home / ".gemini"):
            continue
        for skill in directory.glob("*/SKILL.md"):
            name = skill.parent.name
            if name in managed and skill.parent.resolve() != managed[name]:
                problems.append(f"Conflicting skill {skill.parent}")
    return problems


def probe(command, requests, home, timeout=35):
    """Read JSON protocol responses without sending a model turn."""
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8", cwd=home, start_new_session=os.name != "nt")
    # Blocking reads and writes belong to the worker. The deadline must hold
    # even if a descendant inherits a pipe after the client exits.
    result = Future()

    def exchange():
        try:
            with proc.stdin, proc.stdout:
                for message, accept in requests:
                    proc.stdin.write(json.dumps(message) + "\n")
                    proc.stdin.flush()
                    for line in proc.stdout:
                        reply = json.loads(line)
                        if reply.get("error"):
                            raise ValueError("Protocol error")
                        if accept(reply):
                            break
                    else:
                        raise ValueError("No discovery response")
                result.set_result(reply)
        except Exception as exc:
            if not result.done():
                result.set_exception(exc)

    worker = threading.Thread(target=exchange, daemon=True)
    worker.start()
    try:
        return result.result(timeout=timeout)
    finally:
        if os.name == "nt":
            if proc.poll() is None:
                try:
                    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                   capture_output=True, timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                if proc.poll() is None:
                    proc.kill()
        else:
            import signal
            def signal_group(sig):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    # macOS can report EPERM for a group with only a zombie.
                    # Never swallow a failure to stop a live client.
                    proc.wait(timeout=0.2)
                    worker.join(timeout=0.2)
                    if worker.is_alive():
                        raise

            signal_group(signal.SIGTERM)
            worker.join(timeout=0.2)
            try:
                proc.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass
            # An orphan can hold the pipe even after its parent was reaped.
            if proc.returncode is None or worker.is_alive():
                signal_group(signal.SIGKILL)
        proc.wait(timeout=2)
        worker.join(timeout=0.2)


def discover(client, home):
    if client == "codex":
        cmd = shutil.which("codex.cmd" if os.name == "nt" else "codex")
        init = dict(id=1, method="initialize", params=dict(clientInfo=dict(name="inventory", version="1.0"),
                                                         capabilities=dict(experimentalApi=True)))
        query = dict(id=2, method="skills/list", params=dict(cwds=[str(home)], forceReload=True))
        reply = probe([cmd or "codex", "app-server"], [(init, lambda d: d.get("id") == 1),
                                                       (query, lambda d: d.get("id") == 2)], home)
        data = reply["result"]["data"][0]
        require(not data["errors"], "Codex skill discovery errors")
        return [s["name"] for s in data["skills"] if s.get("enabled")]
    if client == "claude":
        init = dict(type="control_request", request_id="inventory", request=dict(subtype="initialize"))
        reply = probe(["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"],
                      [(init, lambda d: d.get("type") == "control_response" and
                        d["response"].get("request_id") == "inventory")], home)
        return [s["name"] for s in reply["response"]["response"]["commands"]]
    if client == "agy":
        exe = shutil.which("agy")
        if not exe and os.name == "nt":
            exe = str(home / "AppData/Local/agy/bin/agy.exe")
        init = dict(jsonrpc="2.0", id=1, method="initialize", params=dict(protocolVersion=1, clientCapabilities={}))
        new = dict(jsonrpc="2.0", id=2, method="session/new", params=dict(cwd=str(home), mcpServers=[]))
        reply = probe([exe or "agy", "acp"], [(init, lambda d: d.get("id") == 1),
                      (new, lambda d: "availableCommands" in d.get("params", {}).get("update", {}))], home)
        return [s["name"] for s in reply["params"]["update"]["availableCommands"]]
    if client == "hermes" or client.startswith("hermes/"):
        flags = ["-p", client.split("/", 1)[1]] if "/" in client else []
        output = subprocess.run(["hermes", *flags, "skills", "list", "--enabled-only"], timeout=60,
                                capture_output=True, check=True, encoding="utf-8", errors="replace",
                                env={**os.environ, "COLUMNS": "260", "NO_COLOR": "1"}).stdout
        return [line.split()[1] for line in output.splitlines() if "enabled" in line and
                ("external" in line or "local" in line or "builtin" in line)]
    raise ValueError("Unknown client")


def check_live(cfg, sources, home):
    wanted = expected(sources)
    require(wanted and cfg.get("clients"), "Configure clients and skill sources before live checks")
    problems = []
    clients = list(cfg["clients"])
    if os.name == "nt":
        clients.extend(cfg.get("windows_clients", []))
    for client in clients:
        try:
            names = discover(client, home)
        except (ValueError, TypeError, KeyError, IndexError, OSError, subprocess.SubprocessError) as exc:
            problems.append(f"{client}: discovery unavailable ({type(exc).__name__})")
            continue
        counts = Counter(names)
        missing = sorted(wanted.keys() - counts.keys())
        duplicates = sorted(n for n, count in Counter(x.split(":")[-1] for x in names).items()
                            if n in wanted and count > 1)
        print(f"{client}: {len(wanted) - len(missing)}/{len(wanted)} shared skills discovered")
        if missing:
            problems.append(f"{client}: missing {', '.join(missing)}")
        if client.startswith("hermes"):
            aliases = [name for name in names for prefix in cfg.get("retired_hermes_prefixes", [])
                       if name.startswith(prefix) and name.removeprefix(prefix) in wanted]
            duplicates.extend(aliases)
        if duplicates:
            problems.append(f"{client}: duplicate commands {', '.join(duplicates)}")
    return problems


def agy_manifest(home, sources, apply=False):
    """Point Antigravity directly at verified roots when Windows skips junctions."""
    path = home / ".gemini/config/skills.json"
    original, text = read_file(path)
    data = json.loads(text.removeprefix("\ufeff")) if original is not None else {}
    require(isinstance(data, dict), "Expected an Antigravity skill manifest")
    entries = data.setdefault("entries", [])
    require(isinstance(entries, list) and all(isinstance(e, dict) for e in entries),
            "Invalid Antigravity entries")
    changes = []
    for key, source in sources.items():
        names = sorted(n for n, _ in discover_skills(source))
        if not names:
            continue
        root = source["path"].as_posix()
        matches = [entry for entry in entries if entry.get("path") == root]
        require(len(matches) <= 1, f"Duplicate Antigravity source {key}")
        if not matches:
            entries.append(dict(path=root, include_only=names))
        elif matches[0].get("include_only") == names:
            continue
        else:
            require(set(matches[0]) == {"path", "include_only"}, f"Review Antigravity filters for {key}")
            matches[0]["include_only"] = names
        changes.append(f"Update Antigravity skill directory {key}")
    if apply and changes:
        replace_file(path, original, json.dumps(data, indent=2) + "\n")
    return changes
