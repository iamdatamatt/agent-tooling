"""Read public schemas without sending any local configuration to providers."""
import ast

import requests

from .desktop import read_settings


def describe(root, node, seen=()):
    ref = node.get("$ref", "")
    if ref.startswith("#/") and ref not in seen:
        target = root
        for segment in ref[2:].split("/"):
            target = target.get(segment, {})
        return describe(root, target, (*seen, ref))
    options = {k: node[k] for k in ("type", "enum", "const", "default") if k in node}
    for key in ("oneOf", "anyOf", "allOf"):
        if key in node:
            options[key] = [describe(root, item, seen) for item in node[key]]
    if "properties" in node:
        options["fields"] = {k: describe(root, v, seen) for k, v in node["properties"].items()}
    if isinstance(node.get("items"), dict):
        options["items"] = describe(root, node["items"], seen)
    return options


def hermes_options(path):
    # Inspect the installed source as data only. Never execute a user's Hermes checkout.
    source = path.parent / "hermes-agent/hermes_cli/config_defaults.py"
    if not source.is_file() or not path.is_file():
        return {}
    tree = ast.parse(source.read_text(encoding="utf-8"))
    data = read_settings(path)[1]
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "DEFAULT_CONFIG":
            if not isinstance(node.value, ast.Dict):
                break
            fields = {key.value: {"configured": key.value in data}
                      for key in node.value.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}
            if "approvals" in fields:
                fields["approvals"]["fields"] = {"mode": {"enum": ["manual", "smart", "off"]}}
            return {"source": "Installed Hermes DEFAULT_CONFIG, literal keys only", "options": fields}
    return {}


def catalog(hosts, files):
    result = {}
    hermes = hermes_options(files["hermes"])
    if hermes:
        result["hermes"] = hermes
    for name, spec in hosts.items():
        if "schema" not in spec:
            continue
        response = requests.get(spec["schema"], timeout=20)
        response.raise_for_status()
        root = response.json()
        fields = root.get("properties", {})
        if not fields:
            raise ValueError("Unexpected schema")
        configured = read_settings(files[name])[1] if files[name].is_file() else {}
        result[name] = {
            "source": spec["schema"],
            "configured_outside_schema_count": len(set(configured) - set(fields)),
            "options": {key: {"configured": key in configured, **describe(root, node)}
                        for key, node in fields.items()},
        }
    return result
