"""Pause and resume through the dashboard, remote submission, and actual queue workers."""
from concurrent.futures import ThreadPoolExecutor
import threading
import time

import pytest
from flask import g, request

from devicekit.jobs.service import JobService
from devicekit.services import workflow_screen
from test_automation_screen import app, create, drain_one, fleet, get, start
from test_template_catalog import Host


URL = "/automations/phone-operations"
ADMIN = {"Test-Admin": "yes"}


@pytest.fixture
def dashboard(app):
    @app.application.before_request
    def actor():
        g.principal.is_admin = request.headers.get("Test-Admin") == "yes"
        g.principal.kind = "user"
        g.principal.username = "Maintenance operator"
    return app


def change(app, paused, revision, **extra):
    return app.put(URL, json={"paused": paused, "revision": revision,
                              "reason": "Inspect phone" if paused else "", **extra}, headers=ADMIN)


def test_old_queued_runs_stay_blocked_after_resume(dashboard):
    app = dashboard
    flow = create(app, "Host-only test", steps=[{"type": "wait", "config": {"delay": 0}}])
    old = start(app, flow)
    assert app.put(URL, json={"paused": True, "revision": 0, "reason": "Test"}).status_code == 403
    assert change(app, True, 0, reason="").status_code == 400
    paused = change(app, True, 0).json["admission"]
    assert paused["paused"] and paused["reason"] == "Inspect phone"
    assert app.get(URL).json["admission"] == {"paused": True}
    assert change(app, False, 0).status_code == 409
    refused = get(app, start(app, flow))
    assert refused["status"] == "blocked" and refused["trigger"]["outcome"]["code"] == "admission_paused"
    assert JobService.count() == 1
    assert change(app, False, 1).json["admission"]["revision"] == 2
    drain_one()
    assert get(app, old)["status"] == "blocked"
    fresh = start(app, flow)
    drain_one()
    assert get(app, fresh)["status"] == "completed"


def test_pause_during_contention_keeps_owner_blocks_waiter_and_protects_other_workspace(
        dashboard, fleet, monkeypatch):
    app = dashboard
    entered, release = threading.Event(), threading.Event()
    called = []
    def hold(client, config, device):
        called.append(device)
        entered.set()
        assert release.wait(8)
    monkeypatch.setitem(Host._ext_step_types, "hold_screen", {"execute": hold})
    flow = create(app, "Hold Reader", steps=[{"type": "hold_screen", "config": {}}])
    with ThreadPoolExecutor(2) as pool:
        first = start(app, flow, device_id="usb")
        owner = pool.submit(drain_one)
        try:
            assert entered.wait(4)
            second = start(app, flow, device_id="wifi")
            waiter = pool.submit(drain_one)
            for _ in range(160):
                snapshot = app.get(URL).json
                if snapshot["waiting"]:
                    break
                time.sleep(.025)
            row, = snapshot["owners"]
            assert row["run_id"] == first and row["device"] == "usb"
            row, = snapshot["waiting"]
            assert row["run_id"] == second and row["device"] == "wifi" and row["deadline"] > row["since"]
            hidden = app.get(URL, headers={"Workspace": "another"}).json
            assert hidden["owners"] == hidden["waiting"] == []
            assert change(app, True, 0).status_code == 200
            waiter.result(4)
            assert get(app, second)["status"] == "blocked" and called == ["usb"]
            assert app.get(URL).json["owners"][0]["run_id"] == first
            with pytest.raises(workflow_screen.ScreenUnavailable, match="paused"):
                with workflow_screen.external_screen(Host(), "other"):
                    pytest.fail("acquired a new screen during maintenance")
        finally:
            release.set()
        owner.result(5)
    assert get(app, first)["status"] == "completed" and app.get(URL).json["owners"] == []
    assert change(app, False, 1).status_code == 200
    with workflow_screen.external_screen(Host(), "other"):
        assert app.get(URL, headers=ADMIN).json["owners"][0]["name"] == "Operator or SDK action"
        assert not app.get(URL).json["owners"]
