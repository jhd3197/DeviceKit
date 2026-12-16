"""Test both editor contracts against actual stored workflows and queued graph runs."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from test_automation_screen import create, drain_one, get
from test_template_catalog import Host, app


def chain():
    return {"version": 1, "meta": {"revision": 6}, "nodes": [
        {"id": "w", "type": "dk.wait", "label": "Wait", "config": {"delay": 1}, "position": {"x": 24}},
        {"id": "m", "type": "manual-trigger", "config": {}},
        {"id": "z", "type": "dk.wait", "config": {"delay": 2}},
    ], "edges": [{"id": "first", "source": "m", "target": "w", "sourceHandle": "out", "targetHandle": "in"},
                 {"id": "last", "source": "w", "target": "z"}]}


def test_list_preview_save_and_worker_read_same_graph(app):
    graph = chain()
    url = "/automations/" + create(app, "Ordered", graph=graph, steps=[{"type": "old"}])
    view = app.get(url + "/ordered").json
    assert view["editable"] and [s["id"] for s in view["steps"]] == ["w", "z"]
    assert view["fingerprint"] == app.get(url + "/graph").json["fingerprint"]
    assert app.post(url + "/ordered/preview", json=view).json["graph"] == graph
    steps = [*view["steps"][:1], {"id": "extra", "type": "wait", "config": {"delay": 3}}]
    steps[0]["config"] = {"delay": 4}
    payload = {"steps": steps, "fingerprint": view["fingerprint"]}
    draft = app.post(url + "/ordered/preview", json=payload).json["graph"]
    assert app.get(url + "/graph").json["graph"] == graph
    result = app.put(url, json=payload).json
    saved = app.get(url + "/graph").json
    assert draft == saved["graph"]
    assert result["fingerprint"] == saved["fingerprint"] != view["fingerprint"]
    for doc in (draft, saved["graph"]):
        assert doc["nodes"][0]["position"] == {"x": 24}
        assert doc["nodes"][0]["config"] == {"delay": 4}
        assert doc["edges"][0] == graph["edges"][0]
        assert [e["target"] for e in doc["edges"]] == ["w", "extra"]
        assert doc["meta"] == graph["meta"]
    assert app.put(url + "/graph", json={"graph": graph, "fingerprint": view["fingerprint"]}).status_code == 409
    assert app.post(url + "/run", json={"fingerprint": view["fingerprint"]}).status_code == 409
    run = app.post(url + "/run", json={"fingerprint": saved["fingerprint"]})
    assert run.status_code == 201, run.json
    drain_one()
    record = get(app, run.json["id"])
    assert record["status"] == "completed", record.get("error")


@pytest.mark.parametrize("change", ["branch", "port", "retry", "event", "fanout", "multiple roots"])
def test_complex_graph_remains_viewable_and_cannot_be_overwritten_from_list(app, change):
    doc = chain()
    if change == "branch":
        doc["edges"][1]["source"] = "m"
    if change == "port":
        doc["edges"][1]["sourceHandle"] = "error"
    if change == "retry":
        doc["nodes"][0]["retry"] = {"count": 1}
    if change == "event":
        doc["nodes"][1]["type"] = "dk.event-trigger"
    if change == "fanout":
        doc["nodes"][0]["type"] = "dk.device-fan-out"
    if change == "multiple roots":
        doc["edges"].pop()
    url = "/automations/" + create(app, "Complex", graph=doc)
    view = app.get(url + "/ordered").json
    assert not view["editable"] and len(view["steps"]) == 3
    assert app.put(url, json={"steps": [], "name": "lost"}).status_code == 409
    assert app.get(url).json["graph"] == doc
    assert app.put(url, json={"name": "New name", "fingerprint": view["fingerprint"]}).status_code == 200
    assert app.get(url).json["graph"] == doc


def test_legacy_steps_get_stable_ids_in_both_views(app):
    legacy = [{"type": "wait", "config": {"delay": 1}, **extra}
              for extra in ({}, {"id": "step_0"}, {"id": "trigger"}, {"id": "trigger"})]
    url = "/automations/" + create(app, "Existing", steps=legacy)
    resolved = app.get(url + "/ordered").json["steps"]
    graph = app.get(url + "/graph").json
    assert graph["derived"] and graph["steps"] == resolved
    ids = [n["id"] for n in graph["graph"]["nodes"]]
    assert len(set(ids)) == 5 and ids[1:] == [s["id"] for s in resolved]
    assert app.get(url).json["steps"] == legacy


def test_simultaneous_editors_reject_one_stale_writer(app):
    host = Host()
    flow = host.create_automation("Parallel", graph=chain())
    url = "/automations/" + flow["id"]
    view = app.get(url + "/ordered").json
    gate = Barrier(2)
    def save(kind):
        gate.wait()
        if kind == "graph":
            doc = chain()
            doc["nodes"][0]["label"] = "Graph edit"
            return app.put(url + "/graph", json={"graph": doc, "fingerprint": view["fingerprint"]}).status_code
        return app.put(url, json={"name": "List edit", "fingerprint": view["fingerprint"]}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, ("graph", "list"))) == [200, 409]
