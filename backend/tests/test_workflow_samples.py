"""Private simulation cases follow their workflow and detect a changed draft."""
from devicekit.db import session_scope
from devicekit.models.automation import WorkflowSample
from test_automation_screen import app


def test_step_uses_saved_upstream_ports_and_ignores_later_actions(app):
    steps = [{"id":"source","type":"read_example","config":{"store_as":"book"}},
             {"id":"check","type":"reader_check_saved","config":{"item_id":"{{book_item}}"}},
             {"id":"later","type":"tap","config":{"x":10,"y":20}}]
    flow = app.post("/automations",json={"name":"Shelf check","steps":steps}).json["id"]
    url = f"/automations/{flow}"
    samples = {"source":{"ports":{"out":{"item":"field-notes"}}},
               "check":{"ports":{"out":{"saved":True}}},"later":{"ports":{"out":None}}}
    case = app.post(url+"/samples",json={"name":"Saved shelf","samples":samples}).json["id"]
    del samples["later"]
    args = {"case_id":case,"through_node":"check","samples":samples}
    report = app.post(url+"/simulate",json=args).json
    row, = report["trace"]
    assert row["node_id"] == "check" and row["parameters"]["item_id"] == "field-notes"
    assert report["comparison"]["matches"] and report["context_steps"] >= 1
    samples["source"]["ports"]["out"]["item"] = "reading-list"
    changed = app.post(url+"/simulate",json=args).json
    assert changed["trace"][0]["parameters"]["item_id"] == "reading-list"
    assert changed["comparison"] == {"scope":"step","matches":False,"changed_nodes":["check"]}
    assert app.post(url+"/simulate",json={"through_node":"check"}).status_code == 400
    assert app.post(url+"/samples",json={"name":"partial",**args}).status_code == 400
    assert app.post(url+"/simulate",json={**args,"through_node":"unknown"}).status_code == 400


def test_saved_case_replays_against_changed_draft(app):
    workspace = {"Workspace": "personal"}
    steps = [{"id": "save", "type": "reader_ensure_saved", "config": {"item_id": "{{trigger.item}}"}}]
    flow = app.post("/automations", headers=workspace, json={"name": "Reader", "steps": steps}).json["id"]
    url = f"/automations/{flow}"
    body = {"name": "Saved item", "trigger": {"item": "field-notes"},
            "samples": {"save": {"ports": {"out": {"saved": True}}}}}
    assert app.post(url+"/samples", headers=workspace, json={"name": "Missing input"}).status_code == 400
    response = app.post(url+"/samples", headers=workspace, json=body)
    assert response.status_code == 201, response.json
    case = response.json
    assert app.post(url+"/samples", headers=workspace, json=body).status_code == 409
    assert app.get(url+"/samples", headers=workspace).json["cases"] == [case]
    case_url = url + "/samples/" + case["id"]
    assert app.get(case_url, headers=workspace).json["scenario"]["samples"] == body["samples"]
    assert app.get(case_url, headers={"Workspace": "other"}).status_code == 404
    assert app.get(case_url).status_code == 404

    report = app.post(url+"/simulate", headers=workspace, json={"case_id": case["id"]}).json
    assert report["comparison"] == {"matches": True, "changed_nodes": [], "expected_status": "completed"}
    steps[0]["config"]["item_id"] = "different-item"
    changed = app.post(url+"/simulate", headers=workspace, json={"case_id": case["id"], "steps": steps}).json
    assert changed["comparison"]["changed_nodes"] == ["save"] and not changed["comparison"]["matches"]
    assert app.get(url, headers=workspace).json["steps"][0]["config"]["item_id"] == "{{trigger.item}}"

    clone = app.post(url+"/clone", headers=workspace).json["id"]
    assert app.get(f"/automations/{clone}/samples", headers=workspace).json == {"cases": []}
    assert app.post(f"/automations/{clone}/simulate", headers=workspace, json={"case_id": case["id"]}).status_code == 404
    assert app.delete(url, headers=workspace).status_code in (200, 204)
    with session_scope() as s:
        assert s.get(WorkflowSample, case["id"]) is None
