"""Reader account identity at binding, approval, pickup, click and confirmation."""
import hashlib
import json
from types import SimpleNamespace
import uuid

import pytest

from devicekit.db import session_scope
from devicekit.models.automation import AppAccount
from test_automation_approvals import api, propose, decision
from test_automation_readiness import android, commit, flow, preview
from test_automation_reader import connected_reader
from test_automation_screen import app, create, drain_one, fleet, get, start
from test_template_catalog import Host

ROUTE = "/automations/library/app-account"


@pytest.fixture
def account_phone(android, connected_reader, monkeypatch):
    android.version = 3
    state = SimpleNamespace(active=str(uuid.uuid4()), personal=None, attempts=[], signed_launch=False)
    state.personal = state.active
    command = Host.run_adb_command
    def read(self, args):
        if args[3:5] == ["content", "call"] and "content://org.devicekit.reader.account" in args:
            assert args[:3] == ["-t", "1", "shell"]
            assert args[5:] == ["--user", "0", "--uri", "content://org.devicekit.reader.account", "--method", "current"]
            return "Result: Bundle[{account=" + state.active + "}]" if state.active else "Result: Bundle[{}]"
        return command(self, args)
    monkeypatch.setattr(Host, "run_adb_command", read)
    normal_launch = connected_reader.shell
    def launch(args, timeout):
        assert args[8:10] == ["--es", "account_nonce"] and args[11:13] == ["--es", "account_proof"]
        nonce, proof = args[10], args[13]
        state.signed_launch = proof == hashlib.sha256((nonce + " " + state.active).encode()).hexdigest()
        assert state.signed_launch
        return normal_launch(args[:8], timeout)
    monkeypatch.setattr(connected_reader, "shell", launch)
    return state


def bound(app, name="My reading profile"):
    workflow = flow(app)
    assert commit(app, workflow, preview(app, workflow)).status_code == 200
    args = {"copy":workflow, "name":name}
    plan = app.post(ROUTE, json={**args, "mode":"inspect"})
    assert plan.status_code == 200, plan.json
    response = app.post(ROUTE, json={**args, "mode":"bind", "fingerprint":plan.json["fingerprint"]})
    assert response.status_code == 200, response.json
    return workflow, response.json["assignment"]["app_account"]


def test_reuse_account_and_keep_raw_marker_out_of_stored_and_returned_data(app, account_phone, connected_reader):
    first, alias = bound(app)
    second, reused = bound(app)
    assert reused == alias
    for workflow in (first, second):
        run = start(app, workflow)
        drain_one()
        detail = get(app, run)
        assert detail["status"] == "completed", detail
        assert account_phone.personal not in json.dumps(detail)
    assert account_phone.signed_launch and connected_reader.taps == ["field-notes"]
    with session_scope() as s:
        row = s.query(AppAccount).one()
        assert all(account_phone.personal != getattr(row, c.name) for c in AppAccount.__table__.columns)
    export = app.get(f"/automations/{first}/export")
    assert export.status_code == 200
    assert alias["id"] not in export.get_data(as_text=True) and alias["name"] not in export.get_data(as_text=True)


@pytest.mark.parametrize("switched", [True, False])
def test_switch_or_signout_after_queue_blocks_before_launch(app, account_phone, connected_reader, switched):
    workflow, _ = bound(app)
    run = start(app, workflow)
    account_phone.active = str(uuid.uuid4()) if switched else None
    drain_one()
    detail = get(app, run)
    assert detail["trigger"]["outcome"]["code"] == "app_account_changed"
    assert detail["status"] == "blocked" and connected_reader.item is None
    assert detail["trigger"]["screen"]["state"] == "released"
    assert connected_reader.taps == []


def test_binding_change_needs_fresh_evidence_and_explicit_removal(app, account_phone):
    workflow, alias = bound(app)
    args = {"copy":workflow, "name":"Another alias"}
    old = app.post(ROUTE, json={**args, "mode":"inspect"}).json
    account_phone.active = str(uuid.uuid4())
    assert app.post(ROUTE, json={**args, "mode":"bind", "fingerprint":old["fingerprint"]}).status_code == 409
    assert app.post(ROUTE, json={**args, "name":alias["name"], "mode":"inspect"}).status_code == 409
    assert app.post("/automations/library/assign-phone",json={"copy":workflow,"mode":"clear"}).status_code == 409
    assert app.post(ROUTE,json={**args,"mode":"clear","account_id":"outdated"}).status_code == 409
    assert app.post(ROUTE,json={**args,"mode":"clear","account_id":alias["id"]},headers={"Workspace":"other"}).status_code == 404
    assert app.post(ROUTE,json={**args,"mode":"clear","account_id":alias["id"]}).status_code == 200


def test_changed_account_voids_pending_approval(api, account_phone, connected_reader):
    workflow, alias = bound(api)
    pending = propose(api, workflow)
    assert pending["summary"]["app_accounts"] == [alias["name"]]
    account_phone.active = str(uuid.uuid4())
    result = decision(api, pending)
    assert result.status_code == 409 and result.json["state"] == "changed"
    assert not connected_reader.taps


def test_switch_after_click_opens_review_without_repeating_the_effect(app, account_phone, connected_reader, monkeypatch):
    workflow, _ = bound(app)
    original = connected_reader.click
    def switch_after(timeout):
        original(timeout)
        account_phone.active = str(uuid.uuid4())
    monkeypatch.setattr(connected_reader, "click", switch_after)
    run = start(app, workflow)
    drain_one()
    record = get(app, run)
    assert record["status"] == "failed" and record["review_state"] == "open"
    assert record["trigger"]["effects"][0]["state"] == "unconfirmed"
    assert connected_reader.taps == ["field-notes"]
