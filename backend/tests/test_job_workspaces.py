"""Private workflow jobs keep their workspace across HTTP, live updates and scheduled triggers."""
from flask import Flask, g, request
import pytest

from devicekit.jobs.models import Job
from devicekit.jobs.service import JobService, ScheduledJobService
from devicekit.mixins.events import EventsMixin
from devicekit.routes.jobs import make_blueprint
from devicekit.services.principal import Principal
from test_template_catalog import Host


@pytest.fixture
def jobs(fresh_db):
    host = Host()
    host.init_jobs()
    server = Flask(__name__)
    server.register_blueprint(make_blueprint(host, None))
    @server.before_request
    def identity():
        g.principal = Principal(kind="apikey", workspace_id=request.headers.get("Workspace"),
                                scopes=request.headers.get("Scopes", "automations:read").split(","))
    return host, server.test_client()


def headers(scope, workspace=None):
    return {"Scopes":scope, **({"Workspace":workspace} if workspace else {})}


def test_list_stats_control_and_schedule_delivery_share_the_same_workspace(jobs):
    host, api = jobs
    flows = {}
    runs = {}
    schedules = {}
    for scope in (None, "a", "b"):
        flow = host.create_automation("Private " + str(scope), steps=[{"type":"wait", "config":{"delay":1}}], workspace_id=scope)
        flows[scope] = flow["id"]
        run = host.execute_automation(flow["id"], None)
        runs[scope], = JobService.list(owner_type="automation_run", owner_id=run["id"])
        schedules[scope] = ScheduledJobService.ensure("timer-" + str(scope), "automation.trigger.cron",
            interval_seconds=900, payload={"automation_id":flow["id"]}, owner_type="automation", owner_id=flow["id"])
    system = JobService.enqueue("maintenance", payload={"private_value":"Host-only"})
    machine = headers("automations:read", "a")
    assert api.get("/jobs/stats", headers=machine).json["total"] == 1
    assert [r["id"] for r in api.get("/jobs", headers=machine).json["jobs"]] == [runs["a"]["id"]]
    assert api.get("/jobs", headers=headers("devices:read")).status_code == 403
    assert api.get("/jobs?limit=-1", headers=machine).status_code == 400
    assert api.get("/jobs/"+system["id"], headers=machine).status_code == 404
    for scope in ("b", None):
        other = runs[scope]["id"]
        assert api.get("/jobs/"+other, headers=machine).status_code == 404
        for action in ("cancel","retry"):
            assert api.post("/jobs/"+other+"/"+action, headers=headers("automations:run", "a")).status_code == 404
    assert api.post("/jobs/"+runs["a"]["id"]+"/cancel", headers=machine).status_code == 403
    assert api.post("/jobs/"+runs["a"]["id"]+"/cancel", headers=headers("automations:run", "a")).json["status"] == "cancelled"
    assert api.get("/jobs/"+system["id"], headers=headers("settings:read")).json["payload"]["private_value"] == "Host-only"
    assert api.get("/jobs/"+runs["b"]["id"], headers=headers("*")).status_code == 404
    assert len(api.get("/jobs/schedules", headers=machine).json["schedules"]) == 1
    schedule = "/jobs/schedules/" + str(schedules["a"]["id"])
    assert api.post(schedule+"/run", headers=headers("automations:run", "b")).status_code == 404
    assert api.put(schedule, json={"enabled":False}, headers=headers("automations:write", "b")).status_code == 404
    assert api.put(schedule, json={"enabled":"false"}, headers=headers("automations:write", "a")).status_code == 400
    spawned = api.post(schedule+"/run", headers=headers("automations:run", "a")).json
    assert spawned["visibility_scope"] == "workspace:a"
    assert api.get("/jobs/"+spawned["id"], headers=headers("automations:read", "b")).status_code == 404
    assert api.get("/jobs/stats", headers=machine).json["total"] == 2
    host.delete_automation(flows["a"])
    assert api.get("/jobs/"+runs["a"]["id"], headers=machine).status_code == 200
    assert api.get("/jobs/"+runs["a"]["id"], headers=headers("*")).status_code == 404


def test_sse_filters_queued_events_and_rechecks_revocation_before_delivery():
    bus = EventsMixin()
    reader = Principal(kind="apikey", api_key_id="client", workspace_id="a", scopes=["automations:read"])
    state = {"user":reader}
    stream = bus.sse_stream(reader, refresh=lambda:state["user"])
    assert next(stream).startswith("event: connected")
    bus.broadcast_scoped("automation_run", {"output":"other tenant"}, "workspace:b")
    bus.broadcast_scoped("job", {"id":"host"}, "host")
    bus.broadcast_scoped("automation_run", {"output":"my workspace"}, "workspace:a")
    assert "my workspace" in next(stream)
    bus.broadcast_scoped("automation_run", {"output":"after revocation"}, "workspace:a")
    state["user"] = None
    with pytest.raises(StopIteration):
        next(stream)
    assert not bus._sse_clients


def test_missing_owner_stays_private_and_job_events_only_carry_status(jobs):
    host, api = jobs
    orphan = JobService.enqueue("automation.run", owner_type="automation_run", owner_id="deleted")
    assert api.get("/jobs/"+orphan["id"], headers=headers("*")).status_code == 404
    events = []
    host.broadcast = lambda name, data: events.append((name, data))
    host._emit_job_event("job.running", {**orphan, "payload":{"sample":"private"}, "result":{"sample":"also private"}})
    assert events == [("job", {"event":"job.running","job":{"id":orphan["id"],"kind":"automation.run","status":"pending"}})]
