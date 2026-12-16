"""Describe and fingerprint the exact operations that a local operator can authorize."""
from dataclasses import dataclass
import hashlib
import json

from devicekit.models import Automation
from devicekit.models.automation import FeedConnection, FeedDigest
from devicekit.services import phone_readiness, portable_logic, reader_action, screen_actions, workflow_dependencies, workflow_screen
from devicekit.services.run_reviews import owner_scope
from devicekit.services.template_catalog import ReviewChanged, fingerprint
from devicekit.workflow.doc import validate_doc

CORE = {"wait", *reader_action.SAVE_TYPES, *reader_action.READ_TYPES, "device_health_report", "screen_check"}


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def builtin(client, kind, selected=None):
    from devicekit.mixins.automation import STEP_TYPES
    spec = client.step_type_registry().get(kind)
    expected = STEP_TYPES.get(kind)
    return (kind in CORE and spec is not None and expected is not None
            and kind not in getattr(client, "_ext_step_types", {})
            and all(spec.get(k) is expected.get(k) for k in ("execute", "prepare"))
            and (selected is None or selected.get("execute") is expected["execute"]))


@dataclass
class Plan:
    root: dict
    children: dict
    device: str | None
    summary: dict
    base_signature: str
    signature: str

    def hardware(self, client):
        if not self.device:
            return None
        binding = self.root.get("phone_assignment")
        connection = client.screen_connection(self.device)
        if not binding or not connection or connection[0] != binding.get("identity"):
            raise ValueError("Reconnect the assigned phone and check its identity.")
        packages = self.summary["packages"]
        report = phone_readiness.inspect(client, self.device, connection, packages)
        report = phone_readiness.check_versions(report, phone_readiness.version_ranges(self.root, *self.children.values()))
        if not report["ready"]:
            raise ValueError(" ".join(report["blockers"]))
        if binding.get("android_user") is not None and (
                report["android_user"] != binding["android_user"] or report["user_serial"] != binding.get("user_serial")):
            raise ValueError("The phone is using a different Android profile.")
        from devicekit.services import app_accounts
        for doc in (self.root, *self.children.values()):
            account_binding = doc.get("phone_assignment") or {}
            if account_binding.get("app_account"):
                app_accounts.verify(client, account_binding, connection, owner_scope(self.root.get("workspace_id")))
        return {"identity": connection[0], "connection": connection[1], "android_user": report["android_user"],
                "user_serial": report["user_serial"], "packages": report["packages"]}


def _item_reference(session, workspace, ref):
    if ref is None:
        return None
    if (not isinstance(ref, dict) or set(ref) != {"source_id", "digest_id"}
            or not all(isinstance(k, str) and 1 <= len(k) <= 64 for k in ref.values())):
        raise ValueError("Choose a saved digest in this workspace.")
    source = session.get(FeedConnection, ref["source_id"])
    if not source or not source.enabled or source.owner_scope != owner_scope(workspace):
        raise ValueError("The digest's source is unavailable in this workspace.")
    saved = session.get(FeedDigest, (source.id, ref["digest_id"]))
    if not saved:
        raise ValueError("The reviewed digest is unavailable.")
    return {**ref, "source_name": source.name, "source_revision": source.revision,
            "items": len(saved.item_keys), "content": digest(saved.item_keys)}


def _action(session, client, workspace, node, graph, identity, packages):
    kind = node["type"]
    cfg = node.get("config") or {}
    if node.get("disabled") or (node.get("retry") or {}).get("count", 0) != 0:
        raise ValueError("Remove disabled steps and automatic retries before requesting approval.")
    if graph:
        if kind == "manual-trigger" and not cfg:
            return None
        if kind in portable_logic.TYPES:
            portable_logic.compile_node(kind, cfg, 1, {})
            return None
        if (kind == "call-flow" and isinstance(cfg.get("flowId"), str) and cfg["flowId"].strip()
                and cfg.get("inputs") in (None, "{}", {}) and not cfg.get("device_id")):
            return None
        if not kind.startswith("dk."):
            raise ValueError(f"{kind} has no operator approval description.")
        kind = kind[3:]
    if not builtin(client, kind):
        raise ValueError(f"{kind} has no verified operator approval description.")
    if kind == "wait":
        delay = cfg.get("delay", 1000)
        if type(delay) is not int or not 1 <= delay <= 60000:
            raise ValueError("Use a literal delay from 1 to 60000 milliseconds.")
        return {"action": kind, "description": f"Wait {delay} ms"}
    if not identity:
        raise ValueError("Assign this workflow to a phone before requesting approval.")
    if kind == "device_health_report":
        return {"action": kind, "description": "Read phone battery, storage and screen readiness"}
    if kind in reader_action.SAVE_TYPES + reader_action.READ_TYPES:
        item = cfg.get("item_id")
        if item not in reader_action.ITEMS:
            raise ValueError("Select a specific Reader item before requesting approval.")
        policy = cfg["_reader"] if kind in reader_action.SAVE_TYPES else {"revision": 1}
        packages.add(reader_action.READER)
        description = {"reader_check_saved": "Check that this Reader item is already saved",
                       "reader_ensure_saved": "Ensure this Reader item is saved",
                       "reader_mark_read": "Mark this Reader item as read",
                       "reader_check_read": "Check that this Reader item is already read"}[kind]
        detail = {"action": kind, "description": description, "item": item}
    else:
        row = screen_actions.action_row(session, cfg.get("action_id"), workspace)
        policy = cfg
        version = policy["revision"]
        trial = policy.get("trial") or {}
        if trial.get("identity") == identity:
            version = trial["revision"]
        check = row.history[version-1]
        packages.add(check["package"])
        detail = {"action": kind, "description": "Verify shared screen check", "check": check["name"],
                  "package": check["package"], "selectors": check["selectors"]}
        detail.update({k: check[k] for k in ("landmarks", "version_range") if k in check})
    trial = policy.get("trial") or {}
    detail["revision"] = trial["revision"] if trial.get("identity") == identity else policy["revision"]
    return detail


def prepare(session, client, workflow_id, workspace, item=None, *, checkpoint=None):
    def lookup(key):
        row = session.get(Automation, key)
        return row.to_dict() if row else None
    doc = lookup(workflow_id)
    if not doc or doc["workspace_id"] != workspace:
        raise LookupError("Unknown workflow in this workspace.")
    assignment = doc.get("phone_assignment") or {}
    root, device = screen_actions.pin(doc, workflow_screen.target(doc, None), session=session)
    next_checkpoint = None
    if checkpoint is not None:
        from devicekit.services import approval_action, workflow_checkpoints
        indexes = workflow_checkpoints.positions(root)
        if checkpoint not in indexes:
            raise ReviewChanged("The position of the workflow approval step changed.")
        next_checkpoint = next((index for index in indexes if index > checkpoint), None)
        root = approval_action.pin(client, root, session=session)
    children = workflow_dependencies.collect(root, lookup)
    children = {key: screen_actions.pin(child, device, session=session)[0] for key, child in children.items()}
    actions, versions, packages = [], [], set()
    for definition in [root, *children.values()]:
        graph = definition.get("graph")
        if graph is not None and not validate_doc(graph)["ok"]:
            raise ValueError("Repair the workflow graph before requesting approval.")
        workflow_screen.validate_targets(definition, device)
        bound_device = (definition.get("template_source") or {}).get("device")
        if bound_device and bound_device != device:
            raise ReviewChanged("The child uses a different installed phone binding.")
        binding = definition.get("phone_assignment") or {}
        if binding and (binding.get("device") != device or binding.get("identity") != assignment.get("identity")
                        or binding.get("android_user") != assignment.get("android_user")
                        or binding.get("user_serial") != assignment.get("user_serial")):
            raise ReviewChanged("The child uses a different phone or Android profile.")
        versions.append([definition["id"], fingerprint(definition), binding, definition.get("template_source")])
        nodes = graph["nodes"] if graph else definition.get("steps") or []
        if checkpoint is not None:
            if graph:
                from devicekit.services import graph_checkpoints
                nodes = graph_checkpoints.ordered(graph)
                for node in nodes[:checkpoint]:
                    _action(session,client,workspace,node,graph,assignment.get("identity"),packages)
            nodes = nodes[checkpoint + 1:next_checkpoint]
        for node in nodes:
            action = _action(session, client, workspace, node, graph, assignment.get("identity"), packages)
            if action:
                actions.append({"workflow": definition["name"], **action})
            if len(actions) > 96:
                raise ValueError("An operator can review up to 96 actions at once.")
    if not actions:
        raise ValueError("Choose a workflow with at least one action to review.")
    source = _item_reference(session, workspace, item)
    summary = {"name": root["name"], "actions": actions, "device": device, "binding": assignment.get("name"),
               "packages": sorted(packages), "item": source}
    if root.get("execution_limits"):
        summary["execution_limits"] = root["execution_limits"]
    if checkpoint is not None:
        summary["completed_before_approval"] = checkpoint
        if next_checkpoint is not None:
            summary["next_approval_step"] = next_checkpoint + 1
        if graph := root.get("graph"):
            names = {n["id"]:n.get("label") or n["type"].removeprefix("dk.") for n in graph["nodes"]}
            summary["decisions"] = [{"node":n["id"],"type":n["type"],"condition":n.get("config") or {},
                "paths":[{"port":e.get("sourceHandle") or "out","next":names[e["target"]]} for e in graph["edges"]
                         if e["source"] == n["id"]]} for n in graph_checkpoints.ordered(graph)[checkpoint+1:]
                if n["type"] in ("if","switch")]
    accounts = sorted({binding["name"] for doc in [root, *children.values()]
                       if (binding := (doc.get("phone_assignment") or {}).get("app_account"))})
    if accounts:
        summary["app_accounts"] = accounts
    base = digest([versions, {**summary, "item": None}])
    return Plan(root, children, device, summary, base, digest([base, source]))
