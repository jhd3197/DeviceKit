"""Exercise durable pre-run approval with real jobs, receipts and isolated Android state."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import json
from pathlib import Path
import time
import uuid

from flask import g, request
import pytest

from devicekit.db import session_scope
from devicekit.jobs.models import Job
from devicekit.jobs.service import JobService
from devicekit.models import AutomationRun
from devicekit.models.automation import ScreenReservation, WorkflowApproval
from devicekit.services.principal import Principal
from test_automation_readiness import android, commit, flow, preview
from test_automation_bundles import call, install, transfer
from test_workflow_feed_transport import trusted_server
from test_automation_reader import connected_reader
from test_automation_screen import app, create, drain_one, fleet

ROOT = "/automations/approval-requests"
ADMIN = {"Actor": "operator"}


@pytest.fixture
def api(app):
    @app.application.before_request
    def actor():
        who = request.headers.get("Actor")
        g.principal = Principal(kind="user" if who else "apikey", user_id=who, api_key_id=None if who else "workflow-client",
                                role="admin" if who else None, workspace_id=request.headers.get("Workspace"))
    return app


def propose(api, workflow, **extra):
    data = {"request_id": str(uuid.uuid4()), **extra}
    response = api.post("/automations/"+workflow+"/approval-requests", json=data)
    assert response.status_code == 201, response.json
    return response.json


def decision(api, proposal, choice="approve", headers=ADMIN):
    return api.post(ROOT+"/"+proposal["id"]+"/decision", headers=headers,
                    json={"decision": choice, "fingerprint": proposal["fingerprint"]})


def waiting(api):
    return create(api, "Worker check", steps=[{"type": "wait", "config": {"delay": 1}}])


def test_pending_survives_restart_without_holding_worker_or_screen(api, android, connected_reader, restart, fresh_db):
    workflow = flow(api)
    assert commit(api, workflow, preview(api, workflow)).status_code == 200
    proposal = propose(api, workflow)
    assert proposal["summary"]["actions"][0]["item"] == "field-notes"
    assert proposal["phone"]["packages"] == {"org.devicekit.reader": 2}
    assert propose(api, workflow, request_id=proposal["id"]) == proposal
    with session_scope() as s:
        assert s.query(ScreenReservation).count() == s.query(Job).count() == s.query(AutomationRun).count() == 0
    restart(fresh_db)
    assert api.get(ROOT, headers=ADMIN).json["items"][0] == proposal
    assert decision(api, proposal, headers={}).status_code == 403
    assert decision(api, proposal, headers={**ADMIN, "Workspace": "another"}).status_code == 404
    result = decision(api, proposal)
    assert result.status_code == 200, result.json
    assert result.json["decided_by"] == "operator" and result.json["requested_by"] == "workflow-client"
    assert decision(api, proposal).json["run_id"] == result.json["run_id"]
    assert decision(api, proposal, "decline").status_code == 409
    drain_one()
    record = api.get("/automations/runs/"+result.json["run_id"]).json
    assert record["status"] == "completed", record
    assert record["trigger"]["approval"]["id"] == proposal["id"] and connected_reader.taps == ["field-notes"]
    assert api.get(ROOT+"?state=history").json["count"] == 1 and api.get(ROOT).json["count"] == 0


@pytest.mark.parametrize("change", ["workflow", "phone", "profile", "version", "locked", "expired", "pause"])
def test_stale_review_before_decision_creates_no_job(api, android, connected_reader, fleet, change):
    workflow = flow(api)
    assert commit(api, workflow, preview(api, workflow)).status_code == 200
    proposal = propose(api, workflow)
    if change == "workflow":
        api.put("/automations/"+workflow, json={"steps":[{"type":"reader_ensure_saved","config":{"item_id":"reading-list"}}]})
    elif change == "phone":
        fleet["usb"] = ("replacement", "1")
    elif change == "profile":
        android.serial += 1
    elif change == "version":
        android.version += 1
    elif change == "locked":
        android.locked = True
    elif change == "expired":
        with session_scope() as s:
            s.get(WorkflowApproval, proposal["id"]).expires_at = time.time()-1
    else:
        state = api.put("/automations/phone-operations", headers=ADMIN,
                        json={"paused":True,"revision":0,"reason":"Maintenance"}).json
        api.put("/automations/phone-operations", headers=ADMIN, json={"paused":False,"revision":state["admission"]["revision"]})
    result = decision(api, proposal)
    assert result.status_code == 409 and result.json["state"] in ("changed", "expired"), result.json
    assert not result.json["run_id"] and JobService.count() == 0 and not connected_reader.taps


def test_disconnect_after_approval_before_pickup_blocks_without_effect(api, android, connected_reader, fleet):
    workflow = flow(api)
    commit(api, workflow, preview(api, workflow))
    proposal = propose(api, workflow)
    run = decision(api, proposal).json["run_id"]
    del fleet["usb"]
    drain_one()
    record = api.get("/automations/runs/"+run).json
    assert record["status"] == "blocked" and record["trigger"]["outcome"]["code"] == "approval_changed"
    assert not connected_reader.taps
    with session_scope() as s:
        assert s.query(ScreenReservation).count() == 0


def test_double_approval_and_failed_dispatch_are_atomic(api, monkeypatch):
    proposal = propose(api, waiting(api))
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError("Test interrupted before publish")
        patch.setattr(JobService, "enqueue", fail)
        assert decision(api, proposal).status_code == 500
    assert api.get(ROOT+"/"+proposal["id"]).json["state"] == "pending"
    with session_scope() as s:
        assert s.query(AutomationRun).count() == s.query(Job).count() == 0
    barrier = Barrier(2)
    def approve(who):
        with api.application.test_client() as client:
            barrier.wait(8)
            result = decision(client, proposal, headers={"Actor":who})
            assert result.status_code == 200, result.json
            return result.json["run_id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(approve, ("one", "two")))
    assert runs[0] == runs[1] and JobService.count() == 1
    drain_one()
    assert api.get("/automations/runs/"+runs[0]).json["status"] == "completed"


def test_decline_conflict_unsupported_action_and_foreign_workspace(api):
    workflow = waiting(api)
    proposal = propose(api, workflow)
    assert decision(api, proposal, "decline").json["state"] == "declined"
    assert decision(api, proposal).status_code == 409 and JobService.count() == 0
    assert api.get(ROOT+"/"+proposal["id"], headers={"Workspace":"other"}).status_code == 404
    remote = create(api, "Open external URL", steps=[{"type":"open_url","config":{"url":"https://example.org"}}])
    assert api.post("/automations/"+remote+"/approval-requests", json={"request_id":str(uuid.uuid4())}).status_code == 400


def test_feed_digest_proposes_once_and_waits_for_a_human(api, trusted_server, android, connected_reader):
    workflow = flow(api)
    commit(api, workflow, preview(api, workflow))
    name, _ = trusted_server
    # A workspace binding is required even for a portable parent running entirely on the host.
    headers = {**ADMIN, "Workspace": "home"}
    target = api.post("/automations", json={"name":"After reading", "steps":[{"type":"wait","config":{"delay":1}}]},
                      headers=headers).json["id"]
    source = api.post("/automations/feed-connections", headers=headers, json={"name":"Reading",
                      "url":"https://"+name+"/journal", "kind":"json"}).json["id"]
    bundle = json.loads((Path(__file__).resolve().parents[2] / "examples/template-packages/feed-review-r1.devicekit.json")
                        .read_text(encoding="utf-8"))
    _, imported = transfer(api, bundle, "home")
    call(api, "install", {"item":imported["id"], "inputs":{"2.source_id":source, "5.workflow_id":workflow}}, 400, headers=headers)
    producer = install(api, imported["id"], "home", inputs={"2.source_id":source, "5.workflow_id":target})
    assert call(api, "save", {"copy":producer, "name":bundle["recipe"]["name"]}, headers=headers)["after"] == bundle["recipe"]
    run = api.post("/automations/"+producer+"/run", headers=headers, json={}).json
    drain_one()
    record = api.get("/automations/runs/"+run["id"], headers=headers).json
    assert record["status"] == "completed", record
    proposal, = api.get(ROOT, headers=headers).json["items"]
    assert proposal["parent_run"] == run["id"] and proposal["summary"]["item"]["items"] == 1
    assert not proposal["run_id"] and JobService.count() == 1
    assert "TLS entry" not in json.dumps(proposal)
    # Two workflows proposing the same saved item to the same destination reuse one request.
    item = proposal["summary"]["item"]
    direct = api.post("/automations", headers=headers, json={"name":"Same digest", "steps":[{"type":"propose_workflow",
        "config":{"workflow_id":target, "context_mode":"digest", "item_source":source, "item_digest":item["digest_id"]}}]}).json["id"]
    for _ in range(2):
        queued = api.post("/automations/"+direct+"/run", headers=headers, json={}).json
        drain_one()
        assert api.get("/automations/runs/"+queued["id"], headers=headers).json["status"] == "completed"
    assert api.get(ROOT, headers=headers).json["count"] == 1
    approved = decision(api, proposal, headers=headers)
    assert approved.status_code == 200, approved.json
    drain_one()
    child = api.get("/automations/runs/"+approved.json["run_id"], headers=headers).json
    assert child["status"] == "completed" and child["trigger"]["payload"]["digest"]["digest_id"] == item["digest_id"]
    assert not connected_reader.taps


def test_target_edit_after_parent_queue_and_rehearsal_create_no_request(api):
    target = waiting(api)
    producer = create(api, "Propose a check", steps=[{"type":"propose_workflow","config":{"workflow_id":target}}])
    url = "/automations/"+producer
    plan = api.post(url+"/rehearsal", json={}).json
    simulation = api.post(url+"/rehearsal", json={"commit":True,"fingerprint":plan["fingerprint"]})
    assert simulation.status_code == 201, simulation.json
    drain_one()
    assert api.get(ROOT).json["count"] == 0
    queued = api.post(url+"/run", json={}).json
    assert api.put("/automations/"+target, json={"name":"Revised check"}).status_code == 200
    drain_one()
    record = api.get("/automations/runs/"+queued["id"]).json
    assert record["status"] == "blocked" and record["trigger"]["outcome"]["code"] == "approval_target_changed"
    assert api.get(ROOT).json["count"] == 0
