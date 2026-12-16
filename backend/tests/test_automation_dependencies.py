"""Edits to a child cannot rewrite queued runs or a parent's published revision."""
import pytest

from devicekit.jobs.service import JobService
from test_automation_screen import app, create, drain_one, get, start
from test_template_catalog import Host
from test_workflow_fanout import _run_parent_with_branch_drain


def graph(kind, config):
    return {"version": 1, "meta": {}, "edges": [], "nodes": [{"id": "child", "type": kind, "config": config}]}


def steps(text):
    return [{"id": "log", "type": "capture_revision", "config": {"text": text}}]


@pytest.fixture
def calls(monkeypatch):
    seen = []
    def capture(client, config, device):
        seen.append((config["text"], device))
        return config["text"]
    monkeypatch.setitem(Host._ext_step_types, "capture_revision", {"execute": capture})
    return seen


def test_queued_parent_pins_transitive_calls_and_published_parent_keeps_reviewed_child(app, calls):
    leaf = create(app, "Leaf", steps=steps("first"))
    child = create(app, "Child", graph=graph("call-flow", {"flowId": leaf}))
    parent = create(app, "Parent", graph=graph("call-flow", {"flowId": child}))
    run = start(app, parent, device_id="one")
    plan = app.get(f"/automations/{parent}/activation").json
    assert set(plan["draft"]["_child_revisions"]) == {child, leaf}
    app.put("/automations/" + leaf, json={"steps": steps("second")})
    publish = f"/automations/{parent}/activation"
    assert app.post(publish, json={"action": "publish", "fingerprint": plan["fingerprint"]}).status_code == 409
    plan = app.get(publish).json
    assert app.post(publish, json={"action": "publish", "fingerprint": plan["fingerprint"]}).status_code == 200
    token = Host().ensure_webhook_token(parent)
    app.put("/automations/" + leaf, json={"steps": steps("third")})
    with pytest.raises(ValueError, match="Activate the reviewed draft"):
        Host().create_schedule(parent, "one", 15)
    hook = app.post("/hooks/" + token, json={"device_id": "one"})
    assert hook.status_code == 201
    manual = start(app, parent, device_id="one")
    for run_id, version in [(run, "first"), (hook.json["run_id"], "second"), (manual, "third")]:
        drain_one()
        record = get(app, run_id)
        assert record["status"] == "completed", record["error"]
        assert set(record["trigger"]["child_revisions"]) == {child, leaf}
        assert calls[-1] == (version, "one")


def test_fanout_uses_reviewed_steps_and_deduplicates_device_ids(app, calls):
    child = create(app, "Child", steps=steps("original"))
    parent = create(app, "Two branches", graph=graph("dk.device-fan-out",
        {"automation_id": child, "devices": "a,a,b", "concurrency": 2}))
    run = app.post("/automations/" + parent + "/run", json={}).json
    app.put("/automations/" + child, json={"steps": steps("edited")})
    host = Host()
    result = _run_parent_with_branch_drain(host, run)
    assert result["status"] == "completed"
    assert sorted(calls) == [("original", "a"), ("original", "b")]
    assert len(host.list_automation_runs(automation_id=child)) == 2


def test_workspace_boundary_and_deleted_child(app, calls):
    foreign = Host().create_automation("Private", steps=steps("hidden"), workspace_id="private")["id"]
    parent = create(app, "Parent", graph=graph("call-flow", {"flowId": foreign}))
    assert app.post("/automations/" + parent + "/run", json={}).status_code == 409
    assert JobService.count() == 0
    assert app.get(f"/automations/{parent}/activation").json["blocker"]
    own = create(app, "Owned", steps=steps("same workspace"))
    parent = create(app, "Parent", graph=graph("call-flow", {"flowId": own}))
    run = start(app, parent, device_id="one")
    app.delete("/automations/" + own)
    drain_one()
    assert get(app, run)["status"] == "failed"
    assert calls == []
