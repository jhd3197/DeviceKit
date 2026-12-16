"""Local review and immutable execution plans for explicitly granted data-only packages."""
import hmac
import uuid
from pathlib import Path

import template_policy
from devicekit.db import session_scope
from devicekit.services import approval_plan, portable_logic, run_limits, template_bundles, template_children, workflow_dependencies
from devicekit.services.template_catalog import ReviewChanged, validate_manual_graph
from devicekit.services.template_steps import CHANNEL, SLUG

ACTIONS = {"wait": {"delay"}, "device_health_report": set(), "reader_check_saved": {"item_id"}, "reader_check_read": {"item_id"},
           "screen_check": {"action_id"}}
REMOTE_LIMITS = {"seconds": 180, "attempts": 128, "retries": 0, "branches": 0, "items": 0, "repairs": 0}


def _package(session, workspace, key, *, root=False):
    doc = template_children.local_copy(session, workspace, key)
    if doc.get("has_webhook"):
        raise ValueError("Remote packages must use manual entry points.")
    package = template_children.pin(doc)["package"]
    graph = doc.get("graph")
    validate_manual_graph(graph)
    for node in graph["nodes"] if graph else doc.get("steps", []):
        kind, cfg = node["type"], node.get("config") or {}
        if graph and kind == "call-flow":
            children = (doc["template_source"].get("children") or {}).values()
            if set(cfg) != {"flowId"} or not any(x["workflow"] == cfg["flowId"] for x in children):
                raise ValueError("Every child call needs an exact installed package binding.")
            continue
        if graph and (kind in portable_logic.TYPES or (kind == "manual-trigger" and not cfg)):
            continue
        kind = kind.removeprefix("dk.") if graph else kind
        if root and not graph and len(doc["steps"]) == 1 and kind == CHANNEL:
            if (set(cfg) - {"dry_run","post_key","channel"} or cfg.get("dry_run") != "yes"
                    or cfg.get("post_key") != "piezas" or node.get("disabled") or node.get("retry")):
                raise ValueError("Grant only a single current-edition channel rehearsal with dry_run=yes.")
            continue
        allowed = ACTIONS.get(kind)
        if allowed is None or cfg.keys() - (allowed | ({"critical"} if graph else set())):
            raise ValueError(f"The action {kind} has no remote package review.")
        if kind == "wait" and (type(cfg.get("delay")) is not int or not 1 <= cfg["delay"] <= 5000):
            raise ValueError("Remote waits must use a literal delay of 1 to 5000 milliseconds.")
    return doc, package


def _channel_plan(session, runtime, doc, workspace):
    from devicekit.template_api import _whatsapp, _check_handlers
    from devicekit.services.phone_readiness import PACKAGE
    steps = doc["steps"]
    _check_handlers(session, runtime, steps, None)
    settings, config_digest = _whatsapp(session, revision=3)
    origin = doc["template_source"]["origin"]
    builds = template_bundles.verify_providers(runtime, doc, origin["requires"])
    if builds != origin.get("installed_builds"):
        raise ValueError("Review the package again after updating the channel driver.")
    assignment = doc.get("phone_assignment") or {}
    device = assignment.get("device")
    if (not device or not assignment.get("identity") or assignment.get("android_user") is None
            or assignment.get("user_serial") is None or doc["template_source"].get("device") != device):
        raise ValueError("Check phone readiness and assign this installed channel workflow to its Android profile.")
    package = settings.get("package") or "com.whatsapp.w4b"
    if not isinstance(package, str) or not PACKAGE.fullmatch(package):
        raise ValueError("Choose an installed Android app in the channel driver settings.")
    bound = steps[0]["config"].get("channel")
    channel = settings["channel_name"] if bound in (None, "") else bound
    if (not isinstance(channel,str) or not channel.strip() or channel != channel.strip() or len(channel) > 256
            or "{{" in channel or any(ord(c) < 32 for c in channel)):
        raise ValueError("Bind one literal channel name before granting this workflow.")
    # Carry the reviewed destination all the way into the job, including when the installation uses its local default.
    root = {**doc, "steps":[{**steps[0],"config":{**steps[0]["config"],"channel":channel}}]}
    summary = {"name":doc["name"], "device":device, "binding":assignment.get("name"), "packages":[package],
               "channel_rehearsal":True, "item":None, "actions":[{"workflow":doc["name"],"action":CHANNEL,
               "description":f"Type and clear today's piezas edition in {channel}", "destination":channel,
               "driver_version":origin["requires"][CHANNEL]["version"]}]}
    signature = approval_plan.digest([workspace,template_children.pin(doc),config_digest,builds,summary])
    return approval_plan.Plan(root, {}, device, summary, signature, signature)


def prepare(session, runtime, workspace, key):
    if runtime is None:
        raise ValueError("Run this package through the installed host's managed gateway.")
    root, root_package = _package(session, workspace, key, root=True)
    packages = {key: root_package}
    def lookup(child_id):
        doc, packages[child_id] = _package(session, workspace, child_id)
        return doc
    children = workflow_dependencies.collect(root, lookup)
    if not root.get("graph") and any(step["type"] == CHANNEL for step in root["steps"]):
        plan = _channel_plan(session, runtime, root, workspace)
    else:
        plan = approval_plan.prepare(session, runtime, key, workspace)
    graph_paths = []
    for doc in (root, *children.values()):
        graph = doc.get("graph")
        if graph:
            graph_paths.append({"workflow": doc["name"], "nodes": [
                {"id": node["id"], "type": node["type"], "config": node.get("config", {})} for node in graph["nodes"]],
                "edges": graph["edges"]})
    configured = run_limits.policy(root.get("execution_limits"))
    limits = {k: min(configured[k], maximum) for k, maximum in REMOTE_LIMITS.items()}
    summary = {**plan.summary, "packages_installed": packages, "graphs": graph_paths, "execution_limits": limits}
    signature = approval_plan.digest([workspace, key, plan.base_signature, summary])
    return plan, summary, signature


def local_review(runtime, data, directory):
    if not isinstance(data, dict) or data.keys() - {"workflow", "workspace", "name", "fingerprint"}:
        raise ValueError("Choose an installed package and optional local approval.")
    key = str(uuid.UUID(str(data.get("workflow"))))
    workspace = str(uuid.UUID(str(data["workspace"]))) if data.get("workspace") else None
    path = Path(directory) / "policy.json"
    policy = template_policy.read(path)
    expected = template_policy.fingerprint(policy)
    with session_scope() as session:
        plan, summary, signature = prepare(session, runtime, workspace, key)
    hardware = plan.hardware(runtime)
    binding = {"reconnect":"same_phone_and_profile"} if hardware else {}
    fingerprint = approval_plan.digest([signature, hardware, binding]) if binding else approval_plan.digest([signature, hardware])
    if "name" not in data and "fingerprint" not in data:
        return {"workflow": key, "workspace": workspace, "summary": summary, "phone": hardware, "fingerprint": fingerprint, **binding}
    name = data.get("name")
    if not isinstance(name, str) or not SLUG.fullmatch(name) or name in policy["templates"]:
        raise ValueError("Choose a new template name for this approval.")
    if not isinstance(data.get("fingerprint"), str) or not hmac.compare_digest(fingerprint, data["fingerprint"]):
        raise ReviewChanged("The package, phone or actions changed. Review the complete plan again.")
    policy["templates"][name] = {"id": str(uuid.uuid4()), "device": plan.device,
        "package": {"workflow": key, "workspace": workspace, "signature": signature, "phone": hardware, **binding}}
    template_policy.commit(path, expected, policy, "approve-package", name, "Host CLI")
    return {"approved": name, "fingerprint": fingerprint}


def verified_connection(plan, runtime, grant):
    ref = grant["package"]
    actual = plan.hardware(runtime)
    expected = ref["phone"]
    if actual and expected and ref.get("reconnect") == "same_phone_and_profile":
        # Transport generations change on USB reconnection. Check every other reviewed field.
        expected = {**expected, "connection":actual["connection"]}
    if actual != expected:
        raise ReviewChanged("The approved phone, Android profile or app version changed.")
    if actual:
        return plan.device, (actual["identity"], actual["connection"])


def checked(session, runtime, grant):
    ref = grant["package"]
    plan, summary, signature = prepare(session, runtime, ref["workspace"], ref["workflow"])
    if signature != ref["signature"] or plan.device != grant["device"]:
        raise ReviewChanged("The installed package changed after local approval.")
    plan.root = {**plan.root, "execution_limits": summary["execution_limits"]}
    return plan
