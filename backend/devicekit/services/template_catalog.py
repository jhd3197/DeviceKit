"""Trusted package data → reviewed, workspace-local automation copies.

Clients can choose typed values, never a file path, workflow, or driver.
Catalog installs do not modify the template listener's policy.
"""
import copy
import hashlib
import json
from pathlib import Path
import threading

from devicekit.services.template_steps import CHANNEL, EDITION, check_remote_steps
from devicekit.extension_manifest import version_satisfies
from devicekit.services.workflow_screen import host_only
from devicekit.workflow.doc import TRIGGER_TYPES, validate_doc
from devicekit.workflow.node_pack import SUPPORTED_BUILTINS

CATALOG = Path(__file__).resolve().parents[1] / "templates" / "catalog.json"
_install_lock = threading.Lock()


class ReviewChanged(ValueError):
    """The stored automation no longer matches the preview."""


def validate_manual_graph(graph):
    """Restrict portable imports to manual workflows."""
    if graph is None:
        return
    if (not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list)
            or not isinstance(graph.get("edges"), list) or len(graph["nodes"]) > 64 or len(graph["edges"]) > 256):
        raise ValueError("Use a template graph with up to 64 nodes and 256 connections.")
    try:
        check = validate_doc(graph)
    except (TypeError, KeyError) as exc:
        raise ValueError("Invalid workflow graph.") from exc
    if not check["ok"]:
        raise ValueError(". ".join(check["errors"]))
    if not graph["nodes"]:
        raise ValueError("A workflow template must contain nodes.")
    for node in graph["nodes"]:
        if node["type"] in TRIGGER_TYPES and node["type"] != "manual-trigger":
            raise ValueError("Use a manual trigger in the template. Add automatic triggers in the editor after review.")


def fingerprint(document):
    """Hash the fields actually installed, independent of IDs and timestamps."""
    contents = {k: document.get(k) for k in ("name", "description", "tags", "steps", "graph")}
    if document.get("account_role"):
        contents["account_role"] = document["account_role"]
    return hashlib.sha256(json.dumps(contents, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def catalog():
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def _inputs(fields, values):
    if not isinstance(values, dict) or values.keys() - fields.keys():
        raise ValueError("Only the listed template fields can be changed.")
    result = {}
    for name, field in fields.items():
        value = values.get(name, field["default"])
        if field["type"] == "integer":
            if type(value) is not int or not field["minimum"] <= value <= field["maximum"]:
                raise ValueError(f"{field['label']} must be a whole number from "
                                 f"{field['minimum']} to {field['maximum']}.")
        elif field["type"] == "choice":
            if value not in field["options"]:
                raise ValueError(f"Choose a listed value for {field['label']}.")
        elif field["type"] == "string":
            if (not isinstance(value, str) or not value.strip() or len(value) > field["maxLength"]
                    or "{{" in value or not value.isprintable()):
                raise ValueError(f"{field['label']} must be plain text of up to {field['maxLength']} characters.")
        else:
            raise ValueError("Unsupported input type.")
        result[name] = value
    return result


def preview(client, slug, entry, values, workspace_id=None):
    inputs = _inputs(entry["inputs"], values)
    doc = copy.deepcopy(entry["automation"])
    doc.setdefault("steps", [])
    doc.setdefault("graph", None)
    doc["tags"].append(f"template:{slug}@{entry['version']}")
    graph = doc["graph"]
    validate_manual_graph(graph)
    required_steps = set()
    for i, step in enumerate(graph["nodes"] if graph else doc["steps"]):
        step.setdefault("id", f"s{i+1}")
        for key, value in step["config"].items():
            if isinstance(value, dict) and set(value) == {"$input"}:
                step["config"][key] = inputs[value["$input"]]
        if graph and step["type"] in SUPPORTED_BUILTINS:
            continue
        required_steps.add(step["type"].removeprefix("dk.") if graph else step["type"])
    eligible = not graph and not workspace_id
    if not graph:
        try:
            check_remote_steps(doc["steps"])
        except ValueError:
            eligible = False
    blockers = []
    for required in entry["requires"]:
        ext = client.get_extension(required)
        if not ext or ext.get("status") != "active":
            blockers.append(f"Enable {required} in Extensions to use this template.")
        elif minimum := entry.get("minimum_versions", {}).get(required):
            if not version_satisfies(ext.get("version") or "", minimum):
                blockers.append(f"Update {required} to {minimum} or later in Extensions.")
        if ext and ext.get("status") == "active" and required == "devicekit-whatsapp":
            config = client.get_extension_config_raw(required)
            if EDITION in required_steps:
                eligible = eligible and version_satisfies(ext.get("version") or "", minimum="1.4.0")
            if CHANNEL in required_steps:
                eligible = eligible and version_satisfies(ext.get("version") or "", minimum="1.5.0")
            if not config.get("feed_url"):
                blockers.append("Set the feed URL in WhatsApp extension settings.")
            if CHANNEL in required_steps and not config.get("channel_name"):
                blockers.append("Set the channel name in WhatsApp extension settings.")
    if not blockers:
        for missing in sorted(required_steps - client.get_step_types().keys()):
            blockers.append(f"The {missing} step is unavailable on this host.")
    digest = fingerprint(doc)
    copies = client.list_automations(workspace_id=workspace_id)
    existing = next((a["id"] for a in copies
                     if a.get("workspace_id") == workspace_id and not a.get("has_webhook")
                     and a.get("tags") == doc["tags"] and fingerprint(a) == digest), None)
    return {"automation": doc, "fingerprint": digest, "blockers": blockers,
            "existing_id": existing, "remote_eligible": eligible, "host_only": host_only(client, doc)}


def install(client, slug, entry, values, expected, workspace_id):
    # DeviceKit runs in a single process. Serialize compare-and-create on double
    # submits. Different configurations and edited copies are never overwritten.
    with _install_lock:
        plan = preview(client, slug, entry, values, workspace_id)
        if expected != plan["fingerprint"]:
            return {"error": "Template changed. Review the current preview and try again."}, 409
        if plan["blockers"]:
            return {"error": " ".join(plan["blockers"])}, 409
        if plan["existing_id"]:
            return {"id": plan["existing_id"], "created": False}, 200
        row = client.create_automation(workspace_id=workspace_id, **plan["automation"])
        return {"id": row["id"], "created": True}, 201
