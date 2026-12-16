"""Review one decision boundary in a manual DAG and retain its completed branch state."""
import json

from devicekit.services import approval_plan, portable_logic
from devicekit.services.run_outcomes import BlockRun
from devicekit.workflow.doc import topo_sort, validate_doc

GATE = "dk.wait_for_approval"
MAX_STATE_BYTES = 128 * 1024


class Suspended(Exception):
    """The worker may acknowledge this phase after the approval request commits."""


def ordered(graph):
    valid = validate_doc(graph)
    if not valid["ok"] or len(graph["nodes"]) > 96:
        raise ValueError("Use a valid approval graph with up to 96 nodes.")
    lookup = {node["id"]:node for node in graph["nodes"]}
    return [lookup[key] for key in topo_sort(graph)["order"]]


def inspect(graph):
    nodes = ordered(graph)
    positions = [i for i,node in enumerate(nodes) if node["type"] == GATE]
    if len(positions) != 1 or positions[0] == len(nodes)-1:
        raise ValueError("Place one approval node before the actions it authorizes.")
    if nodes[0]["type"] != "manual-trigger":
        raise ValueError("Start the approval graph with a manual trigger.")
    gate = nodes[positions[0]]["id"]
    parents = {node["id"]:set() for node in nodes}
    children = {key:set() for key in parents}
    for edge in graph["edges"]:
        parents[edge["target"]].add(edge["source"])
        children[edge["source"]].add(edge["target"])
    if any(not parents[node["id"]] for node in nodes[1:]):
        raise ValueError("Connect every node to the manual trigger.")
    def reachable(edges):
        visited, pending = set(), list(edges[gate])
        while pending:
            key = pending.pop()
            if key not in visited:
                visited.add(key)
                pending.extend(edges[key])
        return visited
    before, after = reachable(parents), reachable(children)
    if len(before | after) != len(nodes)-1 or any(children[key] & after for key in before):
        raise ValueError("Route every path from earlier actions to later actions through the approval node.")
    for node in nodes:
        kind = node["type"]
        if (kind not in {"manual-trigger",GATE,*portable_logic.TYPES}
                and (not kind.startswith("dk.") or kind[3:] not in approval_plan.CORE)):
            raise ValueError("Use reviewed Reader, health, wait, screen-check and decision nodes in an approval graph.")
        if (node.get("disabled") or node.get("retry") or
                node.get("runAfter") not in (None,"on-success") and not (kind == "merge" and node["runAfter"] == "always")):
            raise ValueError("Use enabled actions with success routing. A merge can also collect skipped branches.")
    return nodes, positions[0]


def capture(engine,node,inputs):
    key = node["id"]
    state = {"gate":key, "ports":{**engine.node_results,key:{"out":inputs.get("in")}},
             "skipped":engine.skipped, "errored":sorted(engine.errored), "vars":engine.vars}
    try:
        encoded = json.dumps(state,separators=(",",":"),ensure_ascii=True,allow_nan=False)
    except (ValueError,TypeError,RecursionError):
        raise BlockRun("approval_graph_state","The completed nodes produced a value that cannot be retained for approval.") from None
    if len(encoded) > MAX_STATE_BYTES:
        raise BlockRun("approval_graph_state","The completed branch state exceeds the 128 KiB approval limit.")
    return state


def attach(engine,client,record,resume):
    from devicekit.db import session_scope
    from devicekit.services import workflow_checkpoints, workflow_approvals
    nodes,index = inspect(engine.doc)
    gate = nodes[index]["id"]
    if resume:
        scope = record["owner_scope"]
        with session_scope() as session:
            row = workflow_approvals._row(session,None if scope == "global" else scope.removeprefix("workspace:"),resume)
            state = row.proposal.get("graph_state") or {}
            if (row.state != "approved" or row.run_id != record["id"] or state.get("gate") != gate
                    or row.fingerprint != record["trigger"]["approval"]["fingerprint"]):
                raise BlockRun("approval_changed","The approved graph checkpoint is unavailable.")
        prefix = {n["id"] for n in nodes[:index+1]}
        rows = record["step_results"]
        if (len(rows) != len(prefix) or {r.get("node_id") for r in rows} != prefix
                or set(state["ports"]) | set(state["skipped"]) != prefix):
            raise BlockRun("approval_changed","The completed graph branch could not be reconstructed.")
        engine.restore_prefix(index+1, rows,state)
        return
    def reached(node,inputs):
        if record["trigger"].get("rehearsal"):
            return {"out":inputs.get("in")}
        state = capture(engine,node,inputs)
        workflow_checkpoints.suspend(client,record,index,engine.records[gate],
                                    (node.get("config") or {}).get("expires_minutes",15),graph_state=state,
                                    prefix_records=[engine.records[n["id"]] for n in nodes[:index]])
        raise Suspended()
    engine.approval_boundary = (index, gate, reached)
