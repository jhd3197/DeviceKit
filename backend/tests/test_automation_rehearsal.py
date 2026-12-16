"""Exercise the reviewed phone rehearsal through both workers, without calling a live writer."""
import ast

import pytest

from devicekit.jobs.service import JobService
from test_automation_reader import connected_reader
from test_automation_screen import app, create, drain_one, get
from test_template_catalog import Host


def reader_step():
    return {"id": "save", "type": "reader_ensure_saved", "config": {"item_id": "field-notes"}}


def queue(app, flow, **args):
    url = f"/automations/{flow}/rehearsal"
    plan = app.post(url, json=args)
    assert plan.status_code == 200 and not plan.json["blockers"], plan.json
    result = app.post(url, json={**args, "fingerprint": plan.json["fingerprint"], "commit": True})
    assert result.status_code == 201, result.json
    return result.json["id"]


@pytest.mark.parametrize("nested", [False, True])
def test_rehearsal_distinguishes_saved_and_would_save(app, connected_reader, nested):
    child = create(app, "Reader", steps=[reader_step()])
    flow = create(app, "Calls Reader", graph={"version": 1, "edges": [], "nodes": [
        {"id": "nested", "type": "call-flow", "config": {"flowId": child}}]}) if nested else child
    for saved in (False, True):
        if saved:
            connected_reader.saved.add("field-notes")
        run = queue(app, flow, device_id="one")
        drain_one()
        record = get(app, run)
        assert record["status"] == "completed", record
        assert record["trigger"]["type"] == "rehearsal" and record["trigger"]["rehearsal"]["device"] == "one"
        assert connected_reader.taps == [] and bool(connected_reader.saved) == saved
        assert not record["trigger"].get("effects")
        if not nested:
            receipt = ast.literal_eval(record["step_results"][0]["output"])
            assert receipt["would_save"] is (not saved) and receipt["save_taps"] == 0


def test_no_partial_rehearsal_if_later_step_has_no_handler(app, connected_reader):
    flow = create(app, "Unsupported", steps=[reader_step(), {"type": "tap", "config": {"x": 1, "y": 2}}])
    url = f"/automations/{flow}/rehearsal"
    plan = app.post(url, json={"device_id": "one"}).json
    assert plan["blockers"] == ["tap has no rehearsal handler."]
    assert app.post(url, json={"device_id": "one", "commit": True, "fingerprint": plan["fingerprint"]}).status_code == 409
    assert JobService.count() == 0 and connected_reader.item is None


@pytest.mark.parametrize("graph", [False, True])
def test_selected_step_rehearses_only_reviewed_saved_action(app, connected_reader, graph):
    raw = {"id":"raw","type":"tap","config":{"x":3,"y":7}}
    save = {**reader_step(), "label":"Save Field Notes"}
    definition = {"steps":[raw,save]} if not graph else {"graph":{"version":1,
        "nodes":[{**node,"type":"dk."+node["type"],"runAfter":"on-error"} for node in (raw,save)],
        "edges":[{"id":"then","source":"raw","target":"save"}]}}
    flow = create(app,"Test one step",**definition)
    url = f"/automations/{flow}/rehearsal"
    before = app.get(f"/automations/{flow}").json
    assert app.post(url,json={"device_id":"one"}).json["blockers"]
    run = queue(app,flow,device_id="one",step_index=1)
    drain_one()
    receipt = get(app,run)
    assert receipt["status"] == "completed" and receipt["total_steps"] == 1, receipt
    plan = receipt["trigger"]["rehearsal"]
    assert set(plan["handlers"]) == {"reader_ensure_saved"}
    assert plan["selection"]["index"] == 1 and plan["selection"]["id"] == "save"
    assert connected_reader.item == "field-notes" and not connected_reader.saved and not connected_reader.taps
    after = app.get(f"/automations/{flow}").json
    assert (after["steps"],after["graph"]) == (before["steps"],before["graph"])


def test_single_step_review_is_bound_to_whole_draft_and_phone(app, connected_reader):
    step = {"type":"wait","config":{"delay":1}}
    flow = create(app,"Independent steps",steps=[step,reader_step()])
    url = f"/automations/{flow}/rehearsal"
    data = {"device_id":"one","step_index":1}
    plan = app.post(url,json=data).json
    commit = {**data,"commit":True,"fingerprint":plan["fingerprint"]}
    assert app.post(url,json={**commit,"device_id":"two"}).status_code == 409
    assert app.post(url,json={**commit,"step_index":0}).status_code == 409
    assert app.put(f"/automations/{flow}",json={"steps":[{**step,"config":{"delay":2}},reader_step()]}).status_code == 200
    assert app.post(url,json=commit).status_code == 409 and JobService.count() == 0


def test_single_step_requires_literal_saved_inputs(app, connected_reader):
    flow = create(app,"Dynamic steps",steps=[{"type":"wait","config":{"delay":"{{trigger.delay}}"}}])
    url = f"/automations/{flow}/rehearsal"
    for invalid in (-1,1,False,"0",None):
        assert app.post(url,json={"step_index":invalid}).status_code == 400
    assert "workflow inputs" in app.post(url,json={"step_index":0}).json["error"]
    assert app.post(url,json={"step_index":0,"config":{"delay":0}}).status_code == 400
    assert JobService.count() == 0


def test_different_device_or_changed_handler_requires_new_review(app, connected_reader, monkeypatch):
    flow = create(app, "Reader", steps=[reader_step()])
    url = f"/automations/{flow}/rehearsal"
    plan = app.post(url, json={"device_id": "one"}).json
    assert app.post(url, json={"device_id": "two", "commit": True, "fingerprint": plan["fingerprint"]}).status_code == 409
    run = queue(app, flow, device_id="one")
    monkeypatch.setitem(Host._ext_step_types, "reader_ensure_saved", {"execute": lambda *_: pytest.fail("live path")})
    drain_one()
    record = get(app, run)
    assert record["status"] == "blocked" and record["trigger"]["outcome"]["code"] == "rehearsal_changed"
    assert connected_reader.item is None
