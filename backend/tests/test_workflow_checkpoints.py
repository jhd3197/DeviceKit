"""Run durable operator checkpoints through the queue, HTTP decisions and restart recovery."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import time

import pytest

from devicekit.db import session_scope
from devicekit.jobs.models import Job
from devicekit.jobs.service import JobService
from devicekit.models.automation import RunBudget, ScreenReservation, WorkflowApproval
from devicekit.services import run_control, workflow_checkpoints
from test_automation_approvals import ADMIN, ROOT, api, decision
from test_automation_readiness import android, commit, preview
from test_automation_reader import connected_reader
from test_automation_screen import app, create, drain_one, fleet, get, start
from test_template_catalog import Host

GATE = {"type":"wait_for_approval","config":{"expires_minutes":5}}
WAIT = {"type":"wait","config":{"delay":1}}


def waiting_run(api, steps=None, assign=False):
    flow = create(api, "Review remaining steps", steps=steps or [WAIT, GATE, WAIT])
    if assign:
        assert commit(api, flow, preview(api, flow)).status_code == 200
    run = start(api, flow)
    drain_one()
    record = get(api, run)
    assert record["status"] == "awaiting_approval", record
    proposal = api.get(ROOT + "/" + record["trigger"]["checkpoint_id"], headers=ADMIN).json
    return flow, run, proposal


def test_checkpoint_releases_phone_and_resumes_same_run_once(api, android, connected_reader, restart, fresh_db):
    save = lambda item: {"type":"reader_ensure_saved","config":{"item_id":item}}
    flow, run, proposal = waiting_run(api, [save("field-notes"), GATE, save("reading-list")], True)
    assert connected_reader.taps == ["field-notes"]
    assert proposal["summary"]["completed_before_approval"] == 1
    assert [a["item"] for a in proposal["summary"]["actions"]] == ["reading-list"]
    assert get(api, run)["trigger"]["screen"]["state"] == "released"
    with session_scope() as s:
        assert not s.query(ScreenReservation).count()
        assert s.get(RunBudget, run).attempts == 2
    restart(fresh_db)
    assert decision(api, proposal, headers={}).status_code == 403
    result = decision(api, proposal)
    assert result.status_code == 200 and result.json["run_id"] == run, result.json
    assert decision(api, proposal).json["run_id"] == run
    assert run_control.claim(run)[1] is False  # An old initial job cannot replay its successful prefix.
    assert JobService.reconcile_interrupted() == 0
    restart(fresh_db)
    assert Host().reconcile_interrupted_runs() == 0
    drain_one()
    record = get(api, run)
    assert record["status"] == "completed" and record["completed_steps"] == 3, record
    assert connected_reader.taps == ["field-notes", "reading-list"]
    assert [step["status"] for step in record["step_results"]] == ["completed"]*3
    with session_scope() as s:
        assert s.get(RunBudget, run).attempts == 3
        assert s.query(Job).filter_by(owner_type="automation_run",owner_id=run).count() == 2


@pytest.mark.parametrize("cause", ["decline", "cancel", "expire", "edit", "disconnect", "profile", "late-disconnect"])
def test_terminal_decisions_do_not_perform_a_remaining_action(api, android, connected_reader, fleet, cause):
    flow, run, proposal = waiting_run(api, [GATE, {"type":"reader_ensure_saved","config":{"item_id":"field-notes"}}], True)
    if cause == "decline":
        assert decision(api, proposal, "decline").status_code == 200
    elif cause == "cancel":
        assert api.post("/automations/runs/"+run+"/cancel").status_code == 200
    elif cause == "expire":
        with session_scope() as s:
            s.get(WorkflowApproval, proposal["id"]).expires_at = time.time()-1
        workflow_checkpoints.expire_waiting()
    elif cause == "late-disconnect":
        assert decision(api, proposal).status_code == 200
        del fleet["usb"]
        drain_one()
    else:
        if cause == "edit":
            api.put("/automations/"+flow, json={"steps":[GATE,WAIT]})
        elif cause == "disconnect":
            del fleet["usb"]
        else:
            android.serial += 1
        assert decision(api, proposal).status_code == 409
    record = get(api, run)
    assert record["status"] in ("blocked", "cancelled") and not connected_reader.taps, record
    assert record["completed_steps"] == (1 if cause == "late-disconnect" else 0)


def test_rollback_and_concurrent_decision_publish_once(api, monkeypatch):
    _, run, proposal = waiting_run(api)
    with monkeypatch.context() as patch:
        def interrupted(*args, **kwargs):
            raise RuntimeError("Publication failed")
        patch.setattr(JobService, "enqueue", interrupted)
        assert decision(api, proposal).status_code == 500
    assert get(api, run)["status"] == "awaiting_approval"
    barrier = Barrier(2)
    def approve(who):
        with api.application.test_client() as client:
            barrier.wait()
            return decision(client, proposal, headers={"Actor":who}).status_code
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(approve, ("first", "second"))) == [200,200]
    assert JobService.count() == 2
    drain_one()
    assert get(api, run)["status"] == "completed"


@pytest.mark.parametrize("second_decision", ["approve", "decline"])
def test_sequential_approvals_resume_only_the_reviewed_segment(api, android, connected_reader, restart, fresh_db, second_decision):
    def save(item):
        return {"type": "reader_ensure_saved", "config": {"item_id": item}}

    steps = [WAIT, GATE, save("field-notes"), GATE, save("reading-list")]
    _, run, first = waiting_run(api, steps, True)
    assert first["summary"]["next_approval_step"] == 4
    assert [action["item"] for action in first["summary"]["actions"]] == ["field-notes"]
    assert connected_reader.taps == []
    assert decision(api, first).status_code == 200
    drain_one()
    paused = get(api, run)
    assert paused["status"] == "awaiting_approval" and paused["completed_steps"] == 3, paused
    second = api.get(ROOT + "/" + paused["trigger"]["checkpoint_id"], headers=ADMIN).json
    assert second["id"] != first["id"] and "next_approval_step" not in second["summary"]
    assert [action["item"] for action in second["summary"]["actions"]] == ["reading-list"]
    assert connected_reader.taps == ["field-notes"]
    restart(fresh_db)
    assert decision(api, first).status_code == 200
    assert get(api, run)["trigger"]["checkpoint_id"] == second["id"]
    assert decision(api, second, second_decision).status_code == 200
    assert decision(api, second, second_decision).status_code == 200
    assert not run_control.claim(run, first["id"])[1]
    if second_decision == "approve":
        restart(fresh_db)
        assert Host().reconcile_interrupted_runs() == 0
        drain_one()
        assert get(api, run)["status"] == "completed" and connected_reader.taps == ["field-notes", "reading-list"]
    else:
        assert get(api, run)["status"] == "cancelled" and connected_reader.taps == ["field-notes"]
    with session_scope() as session:
        assert session.query(Job).filter_by(owner_type="automation_run", owner_id=run).count() == (3 if second_decision == "approve" else 2)
        assert session.get(RunBudget, run).attempts == (5 if second_decision == "approve" else 4)


@pytest.mark.parametrize("steps", [[GATE], [GATE,GATE,WAIT], [GATE,{"type":"tap","config":{"x":1,"y":2}}],
                                  [GATE,{"type":"wait","config":{"delay":"{{variable}}"}}]])
def test_unreviewable_remainder_rejected_before_queue(api, steps):
    flow = create(api,"Unreviewable", steps=steps)
    result = api.post("/automations/"+flow+"/run",json={})
    assert 400 <= result.status_code < 500, result.json
    assert JobService.count() == 0
