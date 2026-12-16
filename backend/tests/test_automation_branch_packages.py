"""Export decisions from an authored graph, bind private text and execute the installed graph."""
from copy import deepcopy
import json

from test_automation_bundles import app, call, install, transfer
from test_automation_screen import drain_one


def branch_graph():
    nodes = [
        ("begin", "manual-trigger", {}),
        ("sample", "dk.wait", {"delay": 1}),
        ("decide", "switch", {"cases": [{"key": "original_label", "label": "Original private case",
            "rules": {"kind": "group", "combinator": "and", "rules": [
                {"kind": "condition", "left": "input", "op": "=", "right": "Author-only text"}]}}]}),
        ("match", "dk.wait", {"delay": 2}),
        ("fallback", "dk.wait", {"delay": 3}),
        ("join", "merge", {"mode": "first"}),
        ("present", "if", {"condition": "input"}),
        ("result", "flow-output", {}),
    ]
    nodes = [{"id": ident, "type": kind, "config": cfg} for ident, kind, cfg in nodes]
    nodes[5]["runAfter"] = "always"
    edges = [("begin", "sample", "out"), ("sample", "decide", "out"), ("decide", "match", "original_label"),
             ("decide", "fallback", "default"), ("match", "join", "out"), ("fallback", "join", "out"),
             ("join", "present", "out"), ("present", "result", "yes")]
    return {"version": 1, "nodes": nodes, "edges": [
        {"id": str(i), "source": a, "target": b, "sourceHandle": port, "targetHandle": "in"}
        for i, (a, b, port) in enumerate(edges)]}


def export(app, graph):
    author = {"Workspace": "author"}
    doc = app.post("/automations", headers=author, json={"name": "Author draft", "graph": graph}).json
    data = {"copy": doc["id"], "name": "Branch check"}
    preview = call(app, "save", data, headers=author)
    item = call(app, "save", {**data, "commit": True, "fingerprint": preview["fingerprint"]}, headers=author)
    return call(app, "export-bundle", {"item": item["id"], "slug": "branch-check"}, headers=author)["bundle"]


def test_two_local_bindings_route_opposite_ways_and_join(app):
    bundle = export(app, branch_graph())
    assert bundle["format"] == "devicekit-template/3" and bundle["requires"] == {"wait": None}
    encoded = json.dumps(bundle)
    assert all(local not in encoded for local in ("Author-only text", "Original private case", "original_label"))
    path, = bundle["recipe"]["inputs"]
    _, item = transfer(app, bundle, "installed")
    headers = {"Workspace": "installed"}
    for match, chosen, other, output in (("Waited 1ms", "s4", "s5", "Waited 2ms"),
                                         ("Something else", "s5", "s4", "Waited 3ms")):
        flow = install(app, item["id"], "installed", inputs={path: match})
        run = app.post(f"/automations/{flow}/run", headers=headers, json={})
        assert run.status_code == 201, run.json
        drain_one()
        record = app.get("/automations/runs/" + run.json["id"], headers=headers).json
        assert record["status"] == "completed", record
        steps = {step["node_id"]: step for step in record["step_results"]}
        assert steps[chosen]["status"] == "completed" and steps[other]["status"] == "skipped"
        assert steps["s8"]["status"] == "completed" and output in str(steps["s8"]["output"])
        assert record["trigger"]["template_packages"][0]["slug"] == "branch-check"
        again = call(app, "save", {"copy": flow, "name": "Branch check"}, headers=headers)
        assert again["after"] == bundle["recipe"]


def test_branch_package_checks_controls_ports_and_declared_inputs(app):
    bundle = export(app, branch_graph())
    bad_version = {**bundle, "format": "devicekit-template/2"}
    call(app, "import-bundle", {"bundle": bad_version}, 400)
    for key, bad in (("left", "input.password"), ("op", "matches"), ("right", {"$input": "1.other"})):
        changed = deepcopy(bundle)
        rule = changed["recipe"]["graph"]["nodes"][2]["config"]["cases"][0]["rules"]["rules"][0]
        rule[key] = bad
        call(app, "import-bundle", {"bundle": changed}, 400)
    for scope, index, key, value in (("edges", 2, "sourceHandle", "not_a_case"),
                                     ("nodes", 6, "config", {"condition": "input.value + 2"}),
                                     ("nodes", 3, "runAfter", "always")):
        changed = deepcopy(bundle)
        changed["recipe"]["graph"][scope][index][key] = value
        call(app, "import-bundle", {"bundle": changed}, 400)
