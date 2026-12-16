"""Plan a phone rehearsal using explicit, installed rehearsal handlers and pinned snapshots."""
import hashlib
import json

from devicekit.services import screen_actions, workflow_dependencies, workflow_screen
from devicekit.services.run_outcomes import BlockRun
from devicekit.services.template_catalog import ReviewChanged, fingerprint
from devicekit.workflow.doc import TRIGGER_TYPES, validate_doc

LOGIC = {*TRIGGER_TYPES, "flow-input", "flow-output", "if", "switch", "set-var", "merge", "for-each", "call-flow"}


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def contract(spec):
    if not spec or not callable(spec.get("rehearse")):
        return None
    return {"description": spec["rehearsal_description"], "driver": spec.get("driver"), "build": spec.get("driver_build")}


def verify(client, plan):
    for kind, expected in plan["handlers"].items():
        if contract(client.step_type_registry().get(kind)) != expected:
            raise BlockRun("rehearsal_changed", f"The rehearsal handler for {kind} changed. Review this workflow again.")


def select_step(workflow, index, device):
    graph = workflow.get("graph")
    if graph is not None and not validate_doc(graph)["ok"]:
        raise ValueError("Repair the workflow graph before selecting a step.")
    steps = graph["nodes"] if graph is not None else workflow.get("steps") or []
    if type(index) is not int or not 0 <= index < len(steps):
        raise ValueError("Select one saved workflow step.")
    step = steps[index]
    kind = step["type"]
    if graph is not None:
        if not kind.startswith("dk.") or kind in TRIGGER_TYPES:
            raise ValueError("Select an action. Rehearse the whole workflow to exercise its control flow.")
        kind = kind[3:]
    if kind in {"wait_for_approval", "device-fan-out", "event-trigger"}:
        raise ValueError("Rehearse the whole workflow to exercise this control step.")
    config = step.get("config") or {}
    if "{{" in json.dumps(config):
        raise ValueError("This step uses workflow inputs. Rehearse the whole workflow to supply them.")
    if config.get("device_id") not in (None, "", device):
        raise ValueError("Select the phone saved on this step.")
    # Preserve the original worker semantics for graphs and older step-list workflows.
    if graph is not None:
        # The operator explicitly chose one action, including when it lives on an error branch.
        step = {key: value for key, value in step.items() if key not in {"retry", "runAfter"}}
        root = {**workflow, "graph": {**graph, "nodes": [step], "edges": []}, "steps": []}
    else:
        root = {**workflow, "steps": [step]}
    selection = {"index": index, "id": step.get("id"), "type": kind, "label": step.get("label") or kind,
                 "workflow_fingerprint": fingerprint(workflow)}
    return root, selection


def request_run(client, workflow, args):
    if not isinstance(args, dict) or args.keys() - {"device_id", "commit", "fingerprint", "step_index"}:
        raise ValueError("Expected a phone selection and optional reviewed fingerprint.")
    device = workflow_screen.target(workflow, args.get("device_id"))
    selection = None
    if "step_index" in args:
        workflow, selection = select_step(workflow, args["step_index"], device)
    root, device = screen_actions.pin(workflow, device)
    children = workflow_dependencies.pin_actions(workflow_dependencies.collect(workflow, client.get_automation))
    from devicekit.services import approval_action
    root = approval_action.pin(client, root)
    children = {key: approval_action.pin(client, doc) for key, doc in children.items()}
    docs = [root, *children.values()]
    handlers, blockers = {}, []
    has_device_action = False
    registry = client.step_type_registry()
    for doc in docs:
        binding = (doc.get("phone_assignment") or {}).get("device") or (doc.get("template_source") or {}).get("device")
        if binding:
            if device and device != binding:
                blockers.append("A child workflow uses a different phone.")
            device = device or binding
    for doc in docs:
        graph = doc.get("graph")
        if graph is not None and not validate_doc(graph)["ok"]:
            raise ValueError("Repair the workflow graph before rehearsing.")
        workflow_screen.validate_targets(doc, device)
        for node in graph["nodes"] if graph is not None else doc.get("steps") or []:
            kind = node["type"]
            if graph is not None:
                if kind in LOGIC:
                    continue
                if not kind.startswith("dk."):
                    blockers.append(f"{kind} has no rehearsal handler.")
                    continue
                kind = kind[3:]
            spec = registry.get(kind)
            rule = contract(spec)
            if rule is None:
                blockers.append(f"{kind} has no rehearsal handler.")
            else:
                handlers[kind] = rule
                has_device_action |= spec.get("execution_target") != "host" and kind != "wait"
    if has_device_action and not device:
        blockers.append("Select a phone or save a workflow assignment.")
    versions = [(doc["id"], fingerprint(doc), doc.get("phone_assignment"), doc.get("template_source")) for doc in docs]
    plan = {"device": device, "handlers": handlers, "blockers": list(dict.fromkeys(blockers))}
    if selection is not None:
        plan["selection"] = selection
    if root.get("execution_limits"):
        plan["execution_limits"] = root["execution_limits"]
    plan["fingerprint"] = _hash([versions, plan])
    if args.get("commit") is not True:
        return plan, 200
    if args.get("fingerprint") != plan["fingerprint"] or blockers:
        raise ReviewChanged(" ".join(plan["blockers"]) or "This rehearsal changed. Review the actions and phone again.")
    run = client._queue_snapshot(root, device, "rehearsal", None, False, children, [], rehearsal=plan)
    return run, 201
