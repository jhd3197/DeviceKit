"""Capture same-workspace workflow dependencies before any queued work can run."""
import json

from devicekit.services import screen_actions, template_children
from devicekit.services.template_catalog import ReviewChanged
from devicekit.services.workflow_screen import ScreenStopped


def references(doc):
    keys = {"call-flow": "flowId", "dk.device-fan-out": "automation_id"}
    for node in (doc.get("graph") or {}).get("nodes", []):
        key = keys.get(node.get("type"))
        if key:
            value = (node.get("config") or {}).get(key)
            if isinstance(value, str) and value.strip():
                yield value.strip()


def collect(root, lookup):
    """Freeze each referenced definition once. Runtime call stacks handle cycles."""
    children = {}
    loaded = {root["id"]: root}
    pending = [(root, key) for key in references(root)]
    total_bytes = 0
    while pending:
        parent, key = pending.pop()
        if key not in loaded:
            loaded[key] = lookup(key)
        child = loaded[key]
        if not child or child.get("workspace_id") != root.get("workspace_id"):
            raise ReviewChanged("A child workflow is unavailable in this workspace.")
        template_children.check(parent, key, child)
        if key in children or key == root["id"]:
            continue
        if len(children) >= 64:
            raise ReviewChanged("A run can reference at most 64 child workflows.")
        # Store only fields used for execution, ownership, provenance and target checks.
        doc = {k: child.get(k) for k in ("id", "name", "graph", "steps", "workspace_id",
                                         "phone_assignment", "template_source")}
        if child.get("account_role"):
            doc["account_role"] = child["account_role"]
        total_bytes += len(json.dumps(doc, ensure_ascii=False).encode())
        if total_bytes > 2_000_000:
            raise ReviewChanged("Referenced workflows exceed the 2 MB snapshot limit.")
        children[key] = doc
        pending.extend((doc, child_key) for child_key in references(doc))
    return children


def pin_actions(definitions):
    return {key: screen_actions.pin(doc, None)[0] for key, doc in definitions.items()}


def job_payload(root, children, device, run_id, trigger, *, graph_enabled=True, self_heal=False, ancestors=()):
    """Carry the same installed action contracts and phone bindings through every queue entry point."""
    from devicekit.services.phone_readiness import required_packages, version_ranges
    from devicekit.services.template_catalog import fingerprint
    contracts = {}
    for definition in (root, *children.values()):
        origin = (definition.get("template_source") or {}).get("origin")
        if origin:
            contracts[(origin["sha256"], tuple(sorted(origin.get("installed_builds", {}).items())))] = origin
    if contracts:
        trigger["template_packages"] = list(contracts.values())
    if root.get("phone_assignment"):
        trigger["phone_assignment"] = root["phone_assignment"]
        if root["phone_assignment"].get("android_user") is not None:
            trigger["required_packages"] = required_packages(root, *children.values())
            ranges = version_ranges(root, *children.values())
            if ranges:
                trigger["required_versions"] = ranges
    payload = {"run_id": run_id, "automation_id": root["id"], "device_id": device}
    if graph_enabled and root.get("graph"):
        if children:
            trigger["child_revisions"] = {key: {"name": doc["name"], "fingerprint": fingerprint(doc)}
                                          for key, doc in children.items()}
        payload.update(graph=root["graph"], trigger=trigger, children=children, ancestors=list(ancestors))
    else:
        payload.update(steps=root.get("steps", []), self_heal=self_heal)
    return payload


def check_binding(pinned, current):
    if (not current or pinned.get("workspace_id") != current.get("workspace_id")
            or pinned.get("phone_assignment") != current.get("phone_assignment")
            or (pinned.get("template_source") or {}).get("device") !=
               (current.get("template_source") or {}).get("device")):
        raise ScreenStopped("A child workflow was removed or its phone binding changed. Review the parent workflow.")
