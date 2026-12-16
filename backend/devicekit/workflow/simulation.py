"""Run a draft against JSON samples using the workflow engine's actual routing rules."""
import json
from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore

from devicekit.mixins.automation import AutomationMixin
from devicekit.services.run_outcomes import BlockRun
from devicekit.workflow import control
from devicekit.workflow.doc import identified_steps, linear_steps_to_doc, validate_doc
from devicekit.workflow.engine import WorkflowEngine
from devicekit.workflow.executors import _exec_manual_trigger, _exec_webhook_trigger, _exec_event_trigger
from devicekit.workflow.template import render_config, render_linear_config

MAX_REQUEST_BYTES = 256 * 1024
MAX_TRACE_BYTES = 512 * 1024
_slots = BoundedSemaphore(2)

# Only these functions handle data inline. Every other node, including any future
# registry entry, requires an author-supplied sample when routing reaches it.
LOGIC = {
    "manual-trigger": _exec_manual_trigger, "flow-input": _exec_manual_trigger,
    "webhook-trigger": _exec_webhook_trigger, "dk.event-trigger": _exec_event_trigger,
    "cron-trigger": lambda engine, node, inputs: {"out": engine.trigger},
    "if": control._exec_if, "switch": control._exec_switch, "merge": control._exec_merge,
    "for-each": control._exec_for_each, "flow-output": control._exec_flow_output,
    "set-var": control._exec_set_var,
}


def _size(value, limit):
    total = 0
    for chunk in json.JSONEncoder(allow_nan=False, ensure_ascii=False).iterencode(value):
        total += len(chunk.encode("utf-8"))
        if total > limit:
            raise ValueError("The sample trace exceeds its size limit. Use a smaller input.")
    return total


def _doc(data):
    graph = data.get("graph")
    if "steps" in data:
        steps = data["steps"]
        if graph is not None or not isinstance(steps, list) or len(steps) > 127:
            raise ValueError("Supply one graph or a list of up to 127 steps.")
        if any(not isinstance(s, dict) or not isinstance(s.get("type"), str)
               or not isinstance(s.get("config", {}), dict) for s in steps):
            raise ValueError("Each step needs a type and a configuration object.")
        graph = linear_steps_to_doc({"steps": steps})
    if not isinstance(graph, dict):
        raise ValueError("A workflow graph or steps are required.")
    if any(not isinstance(graph.get(key), list) or len(graph[key]) > limit
           for key, limit in (("nodes", 128), ("edges", 512))):
        raise ValueError("Use a graph with up to 128 nodes and 512 edges.")
    check = validate_doc(graph)
    if not check["ok"]:
        raise ValueError(" ".join(check["errors"]))
    return graph


def simulate(data):
    _size(data, MAX_REQUEST_BYTES)
    graph = _doc(data)
    linear = {step["id"]: step.get("config", {}) for step in identified_steps(data.get("steps", []))}
    nodes = {node["id"]: node for node in graph["nodes"]}
    samples = data.get("samples", {})
    if not isinstance(samples, dict) or samples.keys() - nodes.keys():
        raise ValueError("Every sample must identify a node in this workflow.")
    for sample in samples.values():
        if not isinstance(sample, dict) or set(sample) not in ({"ports"}, {"error"}):
            raise ValueError("Supply either an output port object or an error message for each sample.")
        if "ports" in sample and not isinstance(sample["ports"], dict):
            raise ValueError("Sample ports must be a JSON object.")
        if "error" in sample and not isinstance(sample["error"], str):
            raise ValueError("Sample errors must be text.")
    only = data.get("node_id")
    focus = data.get("through_node")
    if focus is not None and (only is not None or not isinstance(focus, str) or focus not in nodes):
        raise ValueError("Choose one existing step to replay with its earlier sample results.")
    if only is not None:
        if not isinstance(only, str) or only not in nodes:
            raise ValueError("Choose a step in this workflow.")
        graph = {**graph, "nodes": [nodes[only]], "edges": []}
    # Samples are deterministic. One attempt suffices, regardless of live retry delays.
    graph = {**graph, "nodes": [{**node, "retry": {"count": 0}} for node in graph["nodes"]]}
    observations = {}
    missing = None
    budget = MAX_TRACE_BYTES

    def execute(engine, node, inputs):
        nonlocal missing, budget
        nid = node["id"]
        spec = LOGIC.get(node["type"])
        observation = observations[nid] = {"source": "logic", "inputs": inputs}
        if nid in samples or spec is None:
            observation["source"] = "sample"
            config = node.get("config") or {}
            if nid in linear:
                observation["parameters"] = render_linear_config(linear[nid], engine.vars, engine.trigger)
            else:
                parameters = {k: v for k, v in config.items() if k != "critical"} if node["type"].startswith("dk.") else config
                observation["parameters"] = render_config(parameters, inputs.get("in"), engine.vars,
                                                         engine.steps, engine.trigger)
            if nid not in samples:
                missing = nid
                raise BlockRun("sample_required", "Supply a sample for this action.")
            sample = samples[nid]
            if "error" in sample:
                raise ValueError(sample["error"] or "Sample failure")
            result = sample["ports"]
            if "out" in result and node["type"].startswith("dk.") and config.get("store_as"):
                AutomationMixin._store_step_var(engine.vars, node, result["out"])
        else:
            result = spec(engine, node, inputs)
        observation["ports"] = result
        try:
            budget -= _size(observation, budget)
            _size(engine.vars, MAX_REQUEST_BYTES)
        except ValueError as exc:
            observations[nid] = {"source": observation["source"]}
            raise BlockRun("sample_limit", str(exc)) from exc
        return result

    engine = WorkflowEngine(None, graph, trigger=data.get("trigger", {}),
                            executor_resolver=lambda engine, node: execute)
    try:
        result = engine.run(stop_after=focus)
        status, message = result["status"], result["error"]
    except BlockRun as outcome:
        status, message = "blocked", str(outcome)
    report = {"mode": "simulation", "status": status, "message": message,
            "required_sample": missing, "trace": [
                {**record, **observations.get(nid, {})} for nid, record in engine.records.items()
            ]}
    if focus is not None:
        steps = report["trace"]
        report["context_steps"] = sum(step["node_id"] != focus and step["status"] != "skipped" for step in steps)
        report["trace"] = [step for step in steps if step["node_id"] == focus or step["node_id"] == missing]
        if status != "blocked":
            selected = next(step for step in steps if step["node_id"] == focus)
            report.update(status=selected["status"], message=selected.get("error") or
                          (selected.get("output") if selected["status"] == "skipped" else None))
    _size(report, 2 * MAX_TRACE_BYTES)
    return report


def expectations(report):
    """Fingerprint local behavior and portable outcomes without saving a device capture."""
    import hashlib
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    local, portable = {}, {}
    for step in report["trace"]:
        key = step["node_id"]
        local[key] = digest({k: step.get(k) for k in (
            "step_type", "status", "source", "inputs", "parameters", "ports", "error")})
        portable[key] = digest({k: step.get(k) for k in ("step_type", "status", "source", "ports", "error")})
    return {kind: {"status": report["status"], "nodes": values}
            for kind, values in (("local", local), ("portable", portable))}


def simulate_isolated(data, *, batch=False):
    """Keep draft expression evaluation off the service thread and enforce a wall-clock limit."""
    _size(data, MAX_REQUEST_BYTES)
    if not _slots.acquire(blocking=False):
        raise ValueError("Two simulations are running. Try again when one finishes.")
    try:
        child = subprocess.run(
            [sys.executable, "-B", "-m", "devicekit.workflow.simulation", *(["--cases"] if batch else [])],
            input=json.dumps(data).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=Path(__file__).resolve().parents[2], timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if child.returncode or not child.stdout:
            raise ValueError("The sample worker could not finish.")
        reply = json.loads(child.stdout)
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["report"]
    except subprocess.TimeoutExpired:
        raise ValueError("The sample exceeded the 15-second runtime limit.") from None
    finally:
        _slots.release()


if __name__ == "__main__":
    try:
        data = json.load(sys.stdin.buffer)
        if sys.argv[1:] == ["--cases"]:
            scenarios = data.pop("cases")
            if not isinstance(scenarios, list) or not 1 <= len(scenarios) <= 6:
                raise ValueError("Choose between one and six regression cases.")
            reply = {"report": [expectations(simulate({**data, **case})) for case in scenarios]}
        else:
            reply = {"report": simulate(data)}
    except (ValueError, TypeError, RecursionError, MemoryError) as exc:
        reply = {"error": str(exc) or "The sample exceeded the worker's limits."}
    sys.stdout.buffer.write(json.dumps(reply, allow_nan=False).encode())
