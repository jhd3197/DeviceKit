"""Continue a reviewed DAG from its persisted ports and selected branches after host restart."""
from copy import deepcopy
import pytest
from devicekit.db import session_scope
from devicekit.jobs.service import JobService
from devicekit.models.automation import RunBudget, ScreenReservation
from devicekit.services import run_control
from test_workflow_checkpoints import ADMIN, ROOT, api, app, decision, android, connected_reader, commit, preview
from test_automation_screen import create, drain_one, fleet, get, start


def graph():
    nodes = [
        ("begin","manual-trigger",{}), ("first","dk.reader_ensure_saved",{"item_id":"field-notes"}),
        ("gate","dk.wait_for_approval",{"expires_minutes":10}), ("route","if",{"condition":"input"}),
        ("yes","dk.reader_ensure_saved",{"item_id":"reading-list"}),("no","dk.wait",{"delay":1}),
        ("join","merge",{"mode":"first"}), ("end","flow-output",{})]
    edges = [("begin","first","out"),("first","gate","out"),("gate","route","out"),
             ("route","yes","yes"),("route","no","no"),("yes","join","out"),("no","join","out"),("join","end","out")]
    formed = [{"id":k,"type":t,"config":v} for k,t,v in nodes]
    formed[-2]["runAfter"] = "always"
    return {"version":1,"nodes":list(reversed(formed)),"edges":[{"id":str(i),"source":a,"target":b,"sourceHandle":port}
                for i,(a,b,port) in enumerate(edges)]}


def assigned(api,doc):
    flow = create(api,"Review a Reader branch",graph=doc)
    assert commit(api,flow,preview(api,flow)).status_code == 200
    return flow


def test_branch_resumes_after_restart_without_replaying_prefix(api,android,connected_reader,restart,fresh_db):
    flow = assigned(api,graph())
    key = start(api,flow)
    drain_one()
    row = get(api,key)
    assert row["status"] == "awaiting_approval", (row["status"],row["error"],row["trigger"].get("outcome"))
    assert connected_reader.taps == ["field-notes"] and row["completed_steps"] == 2
    assert [r["node_id"] for r in row["step_results"]] == ["begin","first","gate"]
    proposal = api.get(ROOT+"/"+row["trigger"]["checkpoint_id"],headers=ADMIN).json
    assert [a.get("action") for a in proposal["summary"]["actions"]] == ["reader_ensure_saved","wait"]
    assert "graph_state" not in proposal
    with session_scope() as s:
        assert s.query(ScreenReservation).count() == 0
        before = s.get(RunBudget,key).attempts
    restart(fresh_db)
    assert decision(api,proposal).status_code == 200
    assert not run_control.claim(key)[1] and JobService.reconcile_interrupted() == 0
    assert decision(api,proposal).json["run_id"] == key
    drain_one()
    after = get(api,key)
    assert after["status"] == "completed", (after["status"],after["error"],after["trigger"].get("outcome"))
    states = {r["node_id"]:r["status"] for r in after["step_results"]}
    assert states == {"begin":"completed","first":"completed","gate":"completed","route":"completed","yes":"completed",
                      "no":"skipped","join":"completed","end":"completed"}
    assert connected_reader.taps == ["field-notes","reading-list"]
    with session_scope() as s:
        assert s.get(RunBudget,key).attempts == before + 4


def test_skipped_gate_cannot_execute_even_an_always_merge(api,android,connected_reader):
    doc = graph()
    doc["nodes"].append({"id":"filter","type":"if","config":{"condition":"!input"}})
    doc["edges"][1].update(target="filter")
    doc["edges"].append({"id":"filter-gate","source":"filter","target":"gate","sourceHandle":"yes"})
    key = start(api,assigned(api,doc))
    drain_one()
    row = get(api,key)
    assert row["status"] == "completed" and "checkpoint_id" not in row["trigger"]
    assert all(n["status"] == "skipped" for n in row["step_results"] if n["node_id"] in {"gate","yes","join","end"})
    assert connected_reader.taps == ["field-notes"]


@pytest.mark.parametrize("change", ["bypass","second-root","retry","unsupported","changed-output"])
def test_unreviewable_graph_never_starts(api,android,connected_reader,change):
    doc = deepcopy(graph())
    node = next(n for n in doc["nodes"] if n["id"] == "yes")
    if change == "bypass":
        doc["edges"].append({"id":"bypass","source":"first","target":"join"})
    elif change == "second-root":
        doc["nodes"].append({"id":"unbound","type":"dk.wait","config":{"delay":1}})
    elif change == "retry":
        node["retry"] = {"count":1}
    elif change == "unsupported":
        node.update(type="dk.tap",config={"x":1,"y":1})
    else:
        node["config"] = {"item_id":"{{input}}"}
    flow = create(api,"Unreviewable gate",graph=doc)
    response = api.post("/automations/"+flow+"/run",json={"device_id":"usb"})
    assert response.status_code in (400,409), response.json
    assert not connected_reader.taps and JobService.count() == 0
