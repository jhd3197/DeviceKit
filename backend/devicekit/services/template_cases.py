"""Attach intentionally selected, synthetic regression cases to a portable template."""
from copy import deepcopy
import json
import math
import re
import uuid

from devicekit.models.automation import WorkflowSample
from devicekit.services.portable_logic import SENSITIVE
from devicekit.workflow.doc import linear_steps_to_doc

PUBLIC_WORDS = {"saved", "unsaved", "verified", "completed", "failed", "skipped", "blocked", "pending",
                "unchanged", "changed", "new", "duplicate", "manual", "true", "false", "ok", "out", "in"}
PRIVATE_KEY = re.compile(r"account|address|e-?mail|phone|serial|session|identity|android_id|recipient", re.I)
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}")
EXAMPLE = re.compile(r"sample:[A-Za-z0-9 _.-]{1,64}")
SHA = re.compile(r"[a-f0-9]{64}")


def _fixture(value, depth=0):
    if depth > 8:
        raise ValueError("A portable case supports eight nested levels.")
    if value is None or type(value) is bool:
        return
    if type(value) in (float, int) and abs(value) <= 1_000_000 and math.isfinite(value):
        return
    if isinstance(value, str) and (value in PUBLIC_WORDS or EXAMPLE.fullmatch(value)):
        return
    if isinstance(value, dict) and len(value) <= 40:
        for key, child in value.items():
            if not isinstance(key, str) or not KEY.fullmatch(key) or SENSITIVE.search(key) or PRIVATE_KEY.search(key):
                raise ValueError("A portable sample needs public field names. Remove private identifiers and credentials.")
            _fixture(child, depth + 1)
        return
    if isinstance(value, list) and len(value) <= 32:
        for child in value:
            _fixture(child, depth + 1)
        return
    raise ValueError("Use booleans, small numbers, outcome labels or example text beginning with sample: in a portable case.")


def _definition(doc):
    return {"graph":doc["graph"]} if doc.get("graph") is not None else {"steps":doc["steps"]}


def _ids(doc):
    graph = doc.get("graph") or linear_steps_to_doc(doc)
    return [node["id"] for node in graph["nodes"]]


def _scenario(scenario, mapping):
    if not isinstance(scenario, dict) or scenario.keys() - {"trigger","samples","node_id"}:
        raise ValueError("Invalid portable scenario fields.")
    result = {}
    if "trigger" in scenario:
        if not isinstance(scenario["trigger"], dict):
            raise ValueError("A sample trigger must be an object.")
        _fixture(scenario["trigger"])
        result["trigger"] = scenario["trigger"]
    if "node_id" in scenario:
        if not isinstance(scenario["node_id"], str) or scenario["node_id"] not in mapping:
            raise ValueError("The sampled step changed. Save the case again.")
        result["node_id"] = mapping[scenario["node_id"]]
    if "samples" in scenario:
        samples = scenario["samples"]
        if not isinstance(samples, dict) or samples.keys() - mapping.keys():
            raise ValueError("The sampled steps changed. Save the case again.")
        for sample in samples.values():
            if not isinstance(sample, dict) or set(sample) not in ({"ports"}, {"error"}):
                raise ValueError("Expected sample ports or an example failure.")
            _fixture(sample)
        result["samples"] = {mapping[key]: value for key, value in samples.items()}
    if len(json.dumps(result).encode()) > 16384:
        raise ValueError("Each portable regression case must fit within 16 KiB.")
    return result


def _simulate(doc, scenarios):
    from devicekit.workflow.simulation import simulate_isolated
    return simulate_isolated({**_definition(doc), "cases":scenarios}, batch=True)


def select(session, workflow, recipe, selected):
    if not isinstance(selected, list) or len(selected) > 6 or any(not isinstance(i, str) for i in selected) or len(set(selected)) != len(selected):
        raise ValueError("Choose up to six distinct saved regression cases.")
    if not selected:
        return []
    rows = {r.id:r for r in session.query(WorkflowSample).filter(WorkflowSample.automation_id == workflow.id,
                                                                WorkflowSample.id.in_(selected))}
    if set(selected) != rows.keys():
        raise ValueError("Choose saved cases belonging to this workflow.")
    doc = workflow.to_dict()
    mapping = dict(zip(_ids(doc), _ids(recipe), strict=True))
    scenarios = [_scenario(rows[i].scenario, mapping) for i in selected]
    reports = _simulate(doc, [rows[i].scenario for i in selected])
    result = []
    for key, scenario, report in zip(selected, scenarios, reports):
        row = rows[key]
        if report["local"] != row.expected:
            raise ValueError("The workflow changed since a selected case was saved. Review its results before sharing it.")
        outcome = report["portable"]
        result.append({"name":row.name, "scenario":scenario, "expected":{"status":outcome["status"],
                       "nodes":{mapping[k]:v for k,v in outcome["nodes"].items()}}})
    verify(recipe, result, portable=True)
    return result


def _example(value, fields):
    if isinstance(value, list):
        return [_example(v, fields) for v in value]
    if isinstance(value, dict):
        if set(value) == {"$input"}:
            field = fields[value["$input"]]
            return (field.get("options") or [1 if field.get("type") == "number" else "sample:value"])[0]
        return {key:_example(v, fields) for key,v in value.items()}
    return value


def verify(doc, cases, *, portable=False):
    if not isinstance(cases, list) or not 1 <= len(cases) <= 6:
        raise ValueError("A regression package must include between one and six cases.")
    definition = _example(_definition(doc), doc["inputs"]) if portable else _definition(doc)
    nodes = {key:key for key in _ids(definition)}
    names, scenarios = set(), []
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"name","scenario","expected"}:
            raise ValueError("Invalid portable regression case.")
        name, expected = case["name"], case["expected"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 56 or not name.isprintable() or name in names:
            raise ValueError("Use distinct test names of up to 56 characters.")
        names.add(name)
        if (not isinstance(expected, dict) or set(expected) != {"status","nodes"} or
                expected["status"] not in ("completed","failed","skipped") or not isinstance(expected["nodes"], dict) or
                expected["nodes"].keys() - nodes.keys() or
                any(not isinstance(v, str) or not SHA.fullmatch(v) for v in expected["nodes"].values())):
            raise ValueError("Invalid regression expectations.")
        scenarios.append(_scenario(case["scenario"], nodes))
    reports = _simulate(definition, scenarios)
    for case, report in zip(cases, reports):
        if report["portable"] != case["expected"]:
            raise ValueError("Regression case failed for these bindings: " + case["name"])
    return [report["local"] for report in reports]


def install(session, workflow_id, revision, cases, reports):
    for case, expected in zip(cases, reports):
        name = f"Template v{revision} · {case['name']}"
        identity = str(uuid.uuid5(uuid.NAMESPACE_URL, "devicekit:" + workflow_id + ":" + name))
        existing = session.query(WorkflowSample).filter_by(automation_id=workflow_id, name=name).one_or_none()
        if existing:
            if existing.id != identity or existing.expected != expected or existing.scenario != case["scenario"]:
                raise ValueError("This workflow already uses a different test with the same name.")
        else:
            session.add(WorkflowSample(id=identity, automation_id=workflow_id, name=name,
                                       scenario=deepcopy(case["scenario"]), expected=expected))
