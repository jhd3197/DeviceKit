"""Authoring simulations exercise routing without a device, live registry or queued jobs."""
import pytest

from devicekit.db import session_scope
from devicekit.models import AutomationRun
from devicekit.jobs.models import Job
from devicekit.workflow.simulation import simulate
from test_automation_screen import app, create, drain_one
from test_template_catalog import Host


def test_simulate_saved_and_draft_without_dispatch(app, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Simulation reached a live executor or device.")
    flow = create(app, "Reader sample", steps=[{"id": "save", "type": "reader_ensure_saved",
                  "config": {"item_id": "{{trigger.item}}", "store_as": "reader"}}])
    monkeypatch.setattr(Host, "step_type_registry", forbidden)
    monkeypatch.setattr(Host, "screen_connection", forbidden, raising=False)
    url = f"/automations/{flow}/simulate"
    data = {"trigger": {"item": "field-notes"}}
    blocked = app.post(url, json=data).json
    assert blocked["status"] == "blocked" and blocked["required_sample"] == "save"
    report = app.post(url, json={**data, "samples": {"save": {"ports": {"out": {"saved": True}}}}}).json
    assert report["mode"] == "simulation" and report["status"] == "completed"
    action = report["trace"][1]
    assert action["parameters"]["item_id"] == "field-notes" and action["ports"]["out"]["saved"]
    draft = {"steps": [{"id": "x", "type": "reader_ensure_saved", "config": {}}], "node_id": "x",
             "trigger": 0, "samples": {"x": {"error": "Sample device unavailable"}}}
    report = app.post(url, json=draft).json
    assert report["status"] == "failed" and len(report["trace"]) == 1
    assert report["trace"][0]["inputs"]["in"] == 0
    assert app.get(f"/automations/{flow}").json["steps"][0]["id"] == "save"
    assert app.post(url, json={}, headers={"Workspace": "another"}).status_code == 404
    with session_scope() as s:
        assert s.query(AutomationRun).count() == s.query(Job).count() == 0


def test_linear_sample_matches_parameters_delivered_by_the_worker(app, monkeypatch):
    seen = []
    cfg = {"source": "{{trigger.item}}", "missing": "{{flat_missing}}", "value": "{{previous}}"}
    steps = [{"id": "a", "type": "source_example", "config": {"store_as": "previous"}},
             {"id": "b", "type": "target_example", "config": cfg}]
    monkeypatch.setitem(Host._ext_step_types, "source_example", {"execution_target": "host", "execute": lambda *a: "saved"})
    monkeypatch.setitem(Host._ext_step_types, "target_example", {"execution_target": "host",
                        "execute": lambda _, config, device: seen.append(config)})
    id_ = create(app, "Sample parity", steps=steps)
    payload = {"item": "field-notes"}
    run = Host().execute_automation(id_, None, trigger=payload)
    drain_one()
    assert app.get("/automations/runs/"+run["id"]).json["status"] == "completed"
    samples = {"a": {"ports": {"out": "saved"}}, "b": {"ports": {"out": None}}}
    result = app.post(f"/automations/{id_}/simulate", json={"samples": samples, "trigger": payload}).json
    assert result["trace"][-1]["parameters"] == seen[0] == {
        "source": "field-notes", "missing": "{{flat_missing}}", "value": "saved"}


def test_simulate_routes_by_sample_and_stores_legacy_variables():
    graph = {"version": 1, "nodes": [
        {"id": "source", "type": "dk.read_example", "config": {"store_as": "source"}},
        {"id": "check", "type": "if", "config": {"condition": "input.current"}},
        {"id": "send", "type": "dk.device-fan-out"},
        {"id": "other", "type": "call-flow", "config": {"inputs": "{{source_title}}"}},
    ], "edges": [
        {"source": "source", "target": "check"},
        {"source": "check", "sourceHandle": "yes", "target": "send"},
        {"source": "check", "sourceHandle": "no", "target": "other"},
    ]}
    samples = {"source": {"ports": {"out": {"current": False, "title": "Example"}}},
               "other": {"ports": {"out": "sample child"}}}
    result = simulate({"graph": graph, "samples": samples})
    trace = {record["node_id"]: record for record in result["trace"]}
    assert result["status"] == "completed" and trace["send"]["status"] == "skipped"
    assert trace["other"]["parameters"]["inputs"] == "Example"
    assert trace["check"]["ports"]["no"]["current"] is False


def test_single_node_and_failed_sample_error_branch():
    graph = {"version": 1, "nodes": [
        {"id": "action", "type": "dk.wait", "retry": {"count": 10, "delayMs": 99999}},
        {"id": "recover", "type": "flow-output", "runAfter": "on-error"},
    ], "edges": [{"source": "action", "target": "recover"}]}
    result = simulate({"graph": graph, "samples": {"action": {"error": "Sample timeout"}}})
    assert result["status"] == "completed" and result["trace"][0]["attempts"] == 1
    assert result["trace"][1]["status"] == "completed"
    result = simulate({"graph": graph, "node_id": "action", "trigger": {"hello": "step"},
                       "samples": {"action": {"ports": {"out": 3}}}})
    assert len(result["trace"]) == 1 and result["trace"][0]["inputs"]["in"] == {"hello": "step"}


@pytest.mark.parametrize("bad", [
    {"steps": [None]}, {"steps": [], "samples": {"missing": {"ports": {}}}},
    {"steps": [], "node_id": "missing"}, {"steps": [], "samples": {"trigger": {"ports": []}}},
    {"graph": {"version": 1, "nodes": [{"id": [], "type": "if"}], "edges": []}},
])
def test_bad_sample_request_returns_readable_error(app, bad):
    response = app.post("/automations/simulate", json=bad)
    assert response.status_code == 400 and response.json["error"]
