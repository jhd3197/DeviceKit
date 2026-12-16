"""Lossless list editing for straight-line workflow graphs."""
import uuid

from sqlalchemy import select
from devicekit.db import lock_for_edit

from devicekit.models import Automation
from devicekit.services.template_catalog import ReviewChanged, fingerprint
from devicekit.workflow.doc import DK_STEP_PREFIX, identified_steps, topo_sort, validate_doc
from devicekit.workflow.node_pack import SUPPORTED_BUILTINS


def editing_row(session, automation_id, expected=None):
    # Two tabs may save the same draft concurrently. Lock before comparing the
    # reviewed contents, including when one editor uses the legacy PUT shape.
    query = select(Automation).where(Automation.id == automation_id)
    row = session.scalar(lock_for_edit(session, query))
    if row and expected is not None and fingerprint(row.to_dict()) != expected:
        raise ReviewChanged("Another editor changed this workflow. Reload it before saving.")
    return row


def inspect_order(automation):
    graph = automation.get("graph")
    if graph is None:
        return {"editable": True, "steps": identified_steps(automation.get("steps") or [])}
    valid = validate_doc(graph)
    if not valid["ok"]:
        return {"editable": False, "steps": [], "reason": ". ".join(valid["errors"])}
    nodes = {n["id"]: n for n in graph["nodes"]}
    ordered = [nodes[key] for key in topo_sort(graph)["order"]]
    parents = {key: [] for key in nodes}
    children = {key: [] for key in nodes}
    simple = True
    for edge in graph["edges"]:
        parents[edge["target"]].append(edge)
        children[edge["source"]].append(edge)
        if edge.get("sourceHandle") not in (None, "", "out") or edge.get("targetHandle") not in (None, "", "in"):
            simple = False
    if nodes and sum(not edges for edges in parents.values()) != 1:
        simple = False
    for index, node in enumerate(ordered):
        key, kind = node["id"], node["type"]
        manual = index == 0 and kind == "manual-trigger"
        if (not (manual or kind.startswith(DK_STEP_PREFIX) and kind not in SUPPORTED_BUILTINS)
                or node.get("retry") or node.get("runAfter") not in (None, "on-success")
                or len(parents[key]) > 1 or len(children[key]) > 1):
            simple = False
    steps = []
    for node in ordered:
        if simple and node["type"] == "manual-trigger":
            continue
        step = {"id": node["id"], "type": node["type"].removeprefix(DK_STEP_PREFIX),
                "label": node.get("label", ""), "config": node.get("config") or {}, "order": len(steps)}
        if not simple:
            step["after"] = [{"node": edge["source"], "port": edge.get("sourceHandle") or "out"}
                             for edge in parents[node["id"]]]
        steps.append(step)
    return {"editable": simple, "steps": steps,
            "reason": None if simple else "Use the graph editor to change branches, triggers or execution rules."}


def apply_order(automation, steps):
    if not inspect_order(automation)["editable"]:
        raise ReviewChanged("This workflow uses graph controls. Open the graph editor to change its steps.")
    if not isinstance(steps, list):
        raise ValueError("Expected a list of workflow steps.")
    graph = automation["graph"]
    previous = {n["id"]: n for n in graph["nodes"]}
    trigger = next((n for n in previous.values() if n["type"] == "manual-trigger"), None)
    order = [trigger["id"]] if trigger else []
    updated = {trigger["id"]: trigger} if trigger else {}
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("type"), str) or not step["type"]:
            raise ValueError("Each step needs an action type.")
        if DK_STEP_PREFIX + step["type"] in SUPPORTED_BUILTINS:
            raise ValueError("Use the graph editor to add control nodes.")
        key = step.get("id") or str(uuid.uuid4())
        if not isinstance(key, str) or key in updated:
            raise ValueError("Each step needs a distinct ID.")
        old = previous.get(key, {})
        node = {**old, "id": key, "type": DK_STEP_PREFIX + step["type"], "config": step.get("config", {})}
        if step.get("label") or "label" in old:
            node["label"] = step.get("label", "")
        updated[key] = node
        order.append(key)
    # The node array also determines suffixes for duplicate step slugs.
    # Reordering edges must not silently retarget an existing expression.
    kept = [key for key in previous if key in updated]
    nodes = [updated[key] for key in kept] + [updated[key] for key in order if key not in previous]
    existing = {(e["source"], e["target"]): e for e in graph["edges"]}
    edges = []
    used = {e.get("id") for e in graph["edges"] if isinstance(e.get("id"), str)}
    for src, dst in zip(order, order[1:]):
        edge = existing.get((src, dst))
        if edge is None:
            # A preview and a save of the same edit must produce the same graph.
            key = str(uuid.uuid5(uuid.NAMESPACE_URL, repr((automation["id"], src, dst))))
            while key in used:
                key += "_"
            edge = {"id": key, "source": src, "target": dst}
            used.add(key)
        edges.append(edge)
    result = {**graph, "nodes": nodes, "edges": edges}
    valid = validate_doc(result)
    if not valid["ok"]:
        raise ValueError(". ".join(valid["errors"]))
    return result
