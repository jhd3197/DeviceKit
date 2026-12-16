"""Stage a repaired action on one physical device before changing the workspace default."""
from ast import literal_eval

from devicekit.services import reader_action
from test_automation_library import app, apply, call
from test_automation_reader import ReaderPhone, connected_reader
from test_automation_screen import create, drain_one, fleet, get, start
from test_automation_screen_picker import LayoutPhone
from test_template_catalog import Host


def test_reader_trial_uses_physical_identity_pins_old_runs_and_can_roll_back(app, connected_reader, fleet, monkeypatch):
    first, second = connected_reader, ReaderPhone()
    for phone in (first, second):
        phone.button = reader_action.PREFIX + "add_bookmark"
        phone.item = "field-notes"
    monkeypatch.setattr(Host, "get_device", lambda _, d: second if d == "other" else first)
    flow = create(app, "Reader", steps=[{"type": "reader_ensure_saved", "config": {"item_id": "field-notes"}}])
    old = start(app, flow, device_id="wifi")
    args = {"device": "usb", "trial_device": "usb"}
    changed = apply(app, "repair-reader", **args)
    assert changed["version"] == 2
    drain_one()
    assert get(app, old)["status"] == "failed" and not first.taps
    old_default = start(app, flow, device_id="other")
    drain_one()
    assert get(app, old_default)["status"] == "failed" and not second.taps
    trial = start(app, flow, device_id="wifi")
    drain_one()
    record = get(app, trial)
    assert record["status"] == "completed" and first.taps == ["field-notes"]
    assert literal_eval(record["step_results"][0]["output"])["action_revision"] == 2
    item, = [x for x in app.get("/automations/library").json["items"] if x["kind"] == "reader-save"]
    assert item["selected"] == 1 and item["trial"]["device"] == "usb"
    apply(app, "select-action", item=item["id"], version=2)
    deployed = start(app, flow, device_id="other")
    drain_one()
    assert get(app, deployed)["status"] == "completed" and second.taps == ["field-notes"]
    apply(app, "select-action", item=item["id"], version=1)
    after = start(app, flow, device_id="usb")
    drain_one()
    assert literal_eval(get(app, after)["step_results"][0]["output"])["action_revision"] == 1
    assert len(first.taps) == 1


def test_check_trial_promotion_requires_current_review_and_exports_default(app, fleet, monkeypatch):
    phone = LayoutPhone()
    monkeypatch.setattr(Host, "get_device", lambda _, d: phone, raising=False)
    added = apply(app, "record", name="Reader marker", sample="original", resource=phone.resource)
    check = added["id"]
    new_key = reader_action.PREFIX + "saved_marker"
    apply(app, "record", item=check, sample="updated", resource=new_key, trial_device="usb")
    bundle = call(app, "export-bundle", {"item": added["template"], "slug": "reader-check"})["bundle"]
    assert new_key not in str(bundle) and "usb" not in str(bundle)
    flow = added["automation_id"]
    phone.resource = new_key
    for device, expected in [("wifi", "completed"), ("other", "failed")]:
        run = start(app, flow, device_id=device)
        drain_one()
        assert get(app, run)["status"] == expected
    args = {"item": check, "version": 2}
    plan = call(app, "select-action", args)
    assert plan["prior_trial"]["identity"] == "physical-A"
    assert plan["trial_evidence"]["modes"]["live"]["states"] == {"verified":1}
    assert plan["trial_evidence"]["modes"]["live"]["latest_failure"] is None
    apply(app, "select-action", item=check, version=1)
    call(app, "select-action", {**args, "fingerprint": plan["fingerprint"], "commit": True}, 409)
    run = start(app, flow, device_id="wifi")
    drain_one()
    assert get(app, run)["status"] == "failed"


def test_impact_follows_current_children_and_the_published_snapshot(app):
    marker = reader_action.PREFIX + "saved"
    added = apply(app,"record",name="Saved marker",sample="original",resource=marker)
    child = added["automation_id"]
    def caller(name, target):
        return create(app,name,graph={"version":1,"edges":[],"nodes":[
            {"id":"call","type":"call-flow","config":{"flowId":target}}]})
    parent = caller("Calls the check",child)
    grandparent = caller("Weekly review",parent)
    plan = app.get("/automations/"+grandparent+"/activation").json
    assert app.post("/automations/"+grandparent+"/activation",json={"action":"publish","fingerprint":plan["fingerprint"]}).status_code == 200
    review = {"item":added["id"],"sample":"updated","resource":reader_action.PREFIX+"saved_marker"}
    results = {row["id"]:row for row in call(app,"record",review)["affected"]}
    assert results[child]["draft"] == "direct" and results[parent]["draft"] == "child"
    assert results[grandparent]["active"] == results[grandparent]["draft"] == "child"
    # An edit removes the live dependency from future manual runs. The already-published graph keeps it.
    assert app.put("/automations/"+child,json={"steps":[{"type":"wait","config":{"delay":1}}]}).status_code == 200
    results = call(app,"record",review)["affected"]
    assert results == [{"id":grandparent,"name":"Weekly review","active":"child","draft":None}]

