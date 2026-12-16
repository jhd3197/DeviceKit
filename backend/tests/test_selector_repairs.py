"""Review one saved selector across workers without repeating the failed phone input."""
import json
from types import SimpleNamespace

import pytest

from devicekit.db import session_scope
from devicekit.models import Automation
from test_automation_approvals import ADMIN, api
from test_automation_screen import app, create, drain_one, get
from test_automation_screen_picker import LayoutPhone
from test_template_catalog import Host

PREFIX = "org.devicekit.reader:id/"


@pytest.fixture
def screen(monkeypatch):
    class ControlPhone(LayoutPhone):
        def dump_hierarchy(self):
            return super().dump_hierarchy().replace('password=', 'clickable="true" enabled="true" password=')
    phone = ControlPhone()
    phone.resource = PREFIX + "saved_marker"
    taps = []
    monkeypatch.setattr(Host, "get_device", lambda *_: phone, raising=False)
    monkeypatch.setattr(Host, "screen_connection", lambda *_: ("hardware", "1"), raising=False)
    monkeypatch.setattr(Host, "count_ui_matches", lambda self,device,resourceId: int(resourceId == phone.resource), raising=False)
    monkeypatch.setattr(Host, "exists_by_resource_id", lambda self, rid, device, timeout: rid == phone.resource, raising=False)
    monkeypatch.setattr(Host, "click_by_resource_id", lambda self, rid, device: taps.append(rid), raising=False)
    return phone, taps


def failed(api, original="saved", snapshot=True):
    flow = create(api, "Repair a Reader selector", steps=[
        {"id":"tap","label":"Open saved item","type":"tap_by_resource_id","config":{"resource_id":PREFIX+original}},
        {"id":"later","type":"wait","config":{"delay":1}}])
    if snapshot:
        response = api.post("/automations/schedules",json={"automation_id":flow,"device_id":"one","interval_minutes":10080})
        assert response.status_code == 201, response.json
    queued = api.post(f"/automations/{flow}/run",json={"device_id":"one","self_heal":True},headers=ADMIN)
    assert queued.status_code == 201
    drain_one()
    run = get(api,queued.json["id"])
    return flow, run, "/automations/runs/"+run["id"]+"/selector-repair"


def test_review_updates_only_draft_and_rehearses_without_a_tap(api, screen):
    phone, taps = screen
    flow, run, url = failed(api)
    assert run["status"] == "blocked" and run["trigger"]["outcome"]["code"] == "selector_review", run
    assert run["step_results"][1]["status"] == "skipped" and run["trigger"]["screen"]["state"] == "released"
    assert not run["trigger"].get("effects") and taps == []
    assert api.post(url,json={},headers={"Workspace":"elsewhere",**ADMIN}).status_code == 404
    assert api.post(url,json={}).status_code == 403
    plan = api.post(url,json={},headers=ADMIN).json
    assert plan["method"] == "resource_name" and plan["after"]["config"]["resource_id"] == phone.resource
    assert api.post(url,json={"commit":True,"fingerprint":"outdated"},headers=ADMIN).status_code == 409
    data = {"commit":True,"fingerprint":plan["fingerprint"]}
    applied = api.post(url,json=data,headers=ADMIN).json
    assert applied["state"] == "applied" and api.post(url,json=data,headers=ADMIN).json == applied
    with session_scope() as db:
        row = db.get(Automation,flow)
        assert row.active_revision["steps"][0]["config"]["resource_id"] == PREFIX+"saved"
        assert row.steps[0] == plan["after"]
    path = f"/automations/{flow}/rehearsal"
    selection = {"step_index":0,"device_id":"one"}
    preview = api.post(path,json=selection).json
    assert preview["selection"]["workflow_fingerprint"] == applied["workflow_fingerprint"]
    tested = api.post(path,json={**selection,"commit":True,"fingerprint":preview["fingerprint"]}).json
    drain_one()
    assert get(api,tested["id"])["status"] == "completed" and taps == []
    live = api.post(f"/automations/{flow}/run",json={"device_id":"one"}).json
    drain_one()
    assert get(api,live["id"])["status"] == "completed" and taps == [phone.resource]
    phone.version += 1
    live = api.post(f"/automations/{flow}/run",json={"device_id":"one"}).json
    drain_one()
    assert get(api,live["id"])["trigger"]["outcome"]["code"] == "selector_changed" and len(taps) == 1


def test_edit_after_the_failed_run_invalidates_its_proposal(api, screen):
    flow, run, url = failed(api, snapshot=False)
    plan = api.post(url,json={},headers=ADMIN).json
    assert api.put(f"/automations/{flow}",json={"name":"Changed draft"}).status_code == 200
    assert api.post(url,json={"commit":True,"fingerprint":plan["fingerprint"]},headers=ADMIN).status_code == 409
    assert not get(api,run["id"])["trigger"].get("selector_decision")


def test_model_can_only_nominate_an_observed_resource(api, screen, monkeypatch):
    phone, taps = screen
    seen = []
    def choose(_, missing, choices):
        seen.append((missing, choices))
        return PREFIX+"absent"
    monkeypatch.setattr(Host,"choose_repair_resource",choose,raising=False)
    _, run, url = failed(api,"missing",snapshot=False)
    assert run["status"] == "failed" and seen == [(PREFIX+"missing",[phone.resource])]
    assert api.post(url,json={},headers=ADMIN).status_code == 404 and not taps


def test_worker_reserves_model_usage_and_returns_a_reviewable_resource(api, screen, monkeypatch):
    import prompture
    from devicekit.mixins.nl_automation import NLAutomationMixin
    from devicekit.services import repair_usage
    from test_automation_run_limits import set_limits
    phone, taps = screen
    requests = []
    class Provider:
        def __init__(self, **options):
            assert options["options"] == {"max_tokens":repair_usage.OUTPUT_TOKENS}
            assert options["model_name"] == "fixture/selector"
        def ask(self, prompt):
            requests.append(json.loads(prompt))
            return json.dumps({"resource_id":phone.resource})
    usage = SimpleNamespace(total_tokens=34, cost=.001, usage_records=[{"metadata":{"cost_status":"estimated"}}])
    monkeypatch.setattr(prompture,"Conversation",Provider)
    monkeypatch.setattr(prompture,"UsageSession",lambda:usage)
    monkeypatch.setattr(Host,"_get_nl_model",lambda self:"fixture/selector",raising=False)
    monkeypatch.setattr(Host,"_nl_usage_callbacks",lambda self,session:None,raising=False)
    monkeypatch.setattr(Host,"choose_repair_resource",NLAutomationMixin.choose_repair_resource,raising=False)
    monkeypatch.setattr(repair_usage,"estimate",lambda *_:3500)
    flow, disabled, _ = failed(api,"missing",snapshot=False)
    assert disabled["trigger"]["outcome"]["code"] == "model_budget_disabled" and not requests
    set_limits(api,flow,repair_cents=2)
    run_id = api.post(f"/automations/{flow}/run",json={"device_id":"one","self_heal":True},headers=ADMIN).json["id"]
    drain_one()
    run = get(api,run_id)
    assert run["status"] == "blocked" and run["step_results"][0]["selector_proposal"]["method"] == "model"
    assert requests == [{"missing":PREFIX+"missing","visible_ids":[phone.resource]}] and not taps
    charge, = run["run_limits"]["model"]["entries"]
    assert charge["tokens"] == 34 and charge["reserved_tokens"] > 34
    assert charge["microusd"] == 1000 and charge["reserved_microusd"] == 3500
