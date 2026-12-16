"""Exercise the operator list through the normal API and retain workspace boundaries."""
from datetime import datetime
import time

from devicekit.db import session_scope
from devicekit.jobs.models import ScheduledJob
from devicekit.models.automation import ActionObservation, AutomationRun, AutomationSchedule, WorkflowApproval
from test_automation_approvals import api
from test_automation_screen import app, create, drain_one, start


def test_list_shows_last_live_and_rehearsal_and_oldest_unresolved_decision(api):
    workflow = create(api, "Worker overview", steps=[{"type":"wait","config":{"delay":0}}])
    live = start(api, workflow)
    drain_one()
    path = "/automations/" + workflow + "/rehearsal"
    preview = api.post(path, json={}).json
    rehearsal = api.post(path, json={"commit":True,"fingerprint":preview["fingerprint"]}).json["id"]
    drain_one()
    now = time.time()
    with session_scope() as s:
        for n in range(25):
            s.add(AutomationRun(id="prior"+str(n), automation_id=workflow, owner_scope="global", status="failed",
                                review_state="open", started_at=now-100+n, trigger={}))
        s.add(AutomationRun(id="private", automation_id=workflow, owner_scope="workspace:private",
                            status="failed", started_at=now+100, review_state="open"))
        s.add(ActionObservation(run_id=live, owner_scope="global", device="usb", identity="handset", action="screen_check",
                                action_name="Saved item", revision=2, package="org.devicekit.reader", mode="live",
                                state="verified", observed_at=now))
        for key, expiry, scope in [("expired",-100,"global"),("early",100,"global"),("later",300,"global"),("private",50,"workspace:private")]:
            s.add(WorkflowApproval(id=key, owner_scope=scope, workflow_id=workflow, state="pending", fingerprint=key,
                                   proposal={}, requested_by="operator", created_at=now-300, expires_at=now+expiry))
        s.add(AutomationSchedule(id="interval", automation_id=workflow, enabled=True, next_run_at=now+600, created_at=now))
        s.add(ScheduledJob(name="calendar", kind="automation.trigger.cron", owner_type="automation", owner_id=workflow,
                           enabled=True, next_run_at=datetime.utcfromtimestamp(now+200)))
    def overview():
        return next(row["operations"] for row in api.get("/automations?operations=1").json["automations"] if row["id"] == workflow)
    result = overview()
    assert result["last_live"]["id"] == live and result["last_live"]["status"] == "completed"
    assert result["last_rehearsal"]["id"] == rehearsal
    assert result["last_verified"] == {"run_id":live,"action":"Saved item","at":now}
    assert result["review"] == {"count":25,"id":"prior0"}
    assert result["approval"] == {"count":2,"id":"early"}
    assert result["next_start"]["kind"] == "calendar" and abs(result["next_start"]["at"]-now-200) < .001
    with session_scope() as s:
        s.query(ScheduledJob).filter_by(name="calendar").one().enabled = False
    assert overview()["next_start"] == {"kind":"interval","at":now+600}
    assert all("operations" not in row for row in api.get("/automations").json["automations"])
    assert api.get("/automations?operations=1",headers={"Workspace":"private"}).json["automations"] == []
