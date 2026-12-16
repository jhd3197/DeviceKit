"""Reviews survive restarts and workflow deletion. Resolving one never replays the run."""
from concurrent.futures import ThreadPoolExecutor
import time

import pytest

from devicekit.jobs.service import JobService
from test_template_catalog import Host, app


def interrupted(workspace=None):
    host = Host()
    flow = host.create_automation("Reader", workspace_id=workspace)
    run = host.execute_automation(flow["id"], "phone-a")
    run["status"] = "running"
    host._save_run(run)
    assert host.reconcile_interrupted_runs() == 1
    return flow["id"], run["id"]


def test_review_persists_after_restart_and_workflow_deletion(app, fresh_db, restart):
    flow, run = interrupted("office")
    url = "/automations/runs/" + run
    workspace = {"Workspace": "office"}
    assert app.delete("/automations/" + flow, headers=workspace).status_code == 204
    restart(fresh_db)
    for headers in ({}, {"Workspace": "another"}):
        assert app.get("/automations/run-reviews", headers=headers).json["count"] == 0
        assert app.get("/automations/runs", headers=headers).json["count"] == 0
        assert app.get(url, headers=headers).status_code == 404
        assert app.post(url + "/review", headers=headers, json={}).status_code == 404
    listing = app.get("/automations/run-reviews", headers=workspace).json
    assert listing["count"] == 1 and listing["reviews"][0]["id"] == run
    assert app.get(url, headers=workspace).json["review_state"] == "open"
    jobs = JobService.count()
    payload = {"decision": "observed_complete", "note": "Field notes shows Saved."}
    receipt = app.post(url + "/review", headers=workspace, json=payload).json
    assert receipt["resolved_at"] <= time.time() and receipt["actor"] == "local"
    assert app.post(url + "/review", headers=workspace, json=payload).json == receipt
    assert app.get("/automations/run-reviews", headers=workspace).json["count"] == 0
    assert app.get("/automations/run-reviews?state=resolved", headers=workspace).json["count"] == 1
    restart(fresh_db)
    record = app.get(url, headers=workspace).json
    assert record["review_receipt"] == receipt and record["status"] == "failed"
    assert JobService.count() == jobs


def test_two_reviewers_cannot_overwrite_each_other(app):
    _, run = interrupted()
    url = f"/automations/runs/{run}/review"
    def submit(verdict):
        with app.application.test_client() as client:
            return client.post(url, json={"decision": verdict, "note": "Checked device."}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ["observed_complete", "observed_no_effect"]))
    assert sorted(results) == [200, 409]


@pytest.mark.parametrize("params", ["limit=-1", "offset=-1", "limit=101", "offset=text", "state=all"])
def test_invalid_listing(app, params):
    assert app.get("/automations/run-reviews?" + params).status_code == 400


def test_invalid_observation_leaves_item_open(app):
    _, run = interrupted()
    url = f"/automations/runs/{run}/review"
    for body in ([], {"decision": "retry", "note": "ok"}, {"decision": "closed_unconfirmed", "note": " "},
                 {"decision": "closed_unconfirmed", "note": "x" * 1001}):
        assert app.post(url, json=body).status_code == 400
    assert app.get("/automations/run-reviews").json["count"] == 1
