"""Exercise profile binding through the normal queue without changing a physical phone."""
from types import SimpleNamespace

import pytest

from devicekit.services import phone_readiness, reader_action
from test_automation_reader import connected_reader
from test_automation_screen import app, create, drain_one, fleet, get, start
from test_template_catalog import Host


@pytest.fixture
def android(fleet, monkeypatch):
    state = SimpleNamespace(user=0, serial=4, foreground=0, locked=False, version=2, awake=True)
    def command(self, args):
        assert args[:3] == ["-t", "1", "shell"]
        args = args[3:]
        if args == ["am", "get-current-user"]:
            return str(state.user)
        if args == ["dumpsys", "user"]:
            return f"    UserInfo{{{state.user}:Device owner:xyz}} serialNo={state.serial}"
        if args == ["dumpsys", "activity", "activities"]:
            return f"  topResumedActivity=ActivityRecord{{42 u{state.foreground} org.devicekit.reader/.ReaderActivity}}"
        if args == ["dumpsys", "window", "policy"]:
            return ("  UnrelatedWindow\n    showing=false\n  KeyguardServiceDelegate\n"
                    f"    showing={str(state.locked).lower()}\n    screenState=SCREEN_STATE_{'ON' if state.awake else 'OFF'}\n"
                    "  DifferentWindow\n    showing=false")
        if args == ["pm", "list", "packages", "-e", "--show-versioncode", "--user", str(state.user), reader_action.READER]:
            return f"package:org.devicekit.reader versionCode:{state.version}" if state.version else ""
        if args == ["df", "-k", "/data"]:
            return "/dev/fake 200 100 100 50% /data"
        raise AssertionError(args)
    monkeypatch.setattr(Host, "run_adb_command", command, raising=False)
    return state


def flow(app):
    return create(app, "Reader", steps=[{"type": "reader_ensure_saved", "config": {"item_id": "field-notes"}}])


def preview(app, workflow):
    r = app.post("/automations/library/phone-readiness", json={"copy": workflow, "mode": "fixed", "device": "usb"})
    assert r.status_code == 200, r.json
    return r.json


def commit(app, workflow, evidence):
    return app.post("/automations/library/assign-phone", json={"copy": workflow, "mode": "fixed",
                    "device": "usb", "name": "Reading phone", "fingerprint": evidence["fingerprint"]})


def test_profile_and_app_evidence_checked_twice_without_a_second_tap(app, android, connected_reader):
    workflow = flow(app)
    result = preview(app, workflow)
    assert result["readiness"] == {
        "ready": True, "blockers": [], "free_bytes": 102400, "android_user": 0, "user_serial": 4,
        "foreground_user": 0, "awake": True, "locked": False, "packages": {reader_action.READER: 2}}
    assert app.get("/automations/" + workflow).json["phone_assignment"] is None
    android.version = 3
    assert commit(app, workflow, result).status_code == 409
    assert commit(app, workflow, preview(app, workflow)).json["assignment"]["name"] == "Reading phone"
    for _ in range(2):
        run = start(app, workflow)
        drain_one()
        record = get(app, run)
        assert record["status"] == "completed", record
        assert record["trigger"]["screen"]["readiness"]["packages"] == {reader_action.READER: 3}
    assert connected_reader.taps == ["field-notes"]


@pytest.mark.parametrize(("field", "value", "code"), [
    ("locked", True, "phone_not_ready"), ("awake", False, "phone_not_ready"),
    ("foreground", 10, "phone_not_ready"), ("serial", 15, "profile_changed"),
    ("version", None, "phone_not_ready")])
def test_change_after_enqueue_blocks_before_first_action(app, android, connected_reader, field, value, code):
    workflow = flow(app)
    assert commit(app, workflow, preview(app, workflow)).status_code == 200
    run = start(app, workflow)
    setattr(android, field, value)
    drain_one()
    record = get(app, run)
    assert record["status"] == "blocked" and record["trigger"]["outcome"]["code"] == code
    assert connected_reader.item is None and connected_reader.taps == []
    assert record["trigger"]["screen"]["state"] == "released"


def test_child_profile_rechecked_after_parent_queues(app, android, connected_reader):
    child = flow(app)
    assert commit(app, child, preview(app, child)).status_code == 200
    parent = create(app, "Caller", graph={"version": 1, "edges": [], "nodes": [
        {"id": "call", "type": "call-flow", "config": {"flowId": child}, "retry": {"count": 2}}]})
    run = start(app, parent)
    android.user = android.foreground = 10
    drain_one()
    result = get(app, run)
    assert result["status"] == "blocked" and result["trigger"]["outcome"]["code"] == "profile_changed"
    assert connected_reader.item is None


def test_clearing_queued_assignment_requires_new_run(app, android, connected_reader):
    workflow = flow(app)
    assert commit(app, workflow, preview(app, workflow)).status_code == 200
    run = start(app, workflow)
    assert app.post("/automations/library/assign-phone", json={"copy": workflow, "mode": "clear"}).status_code == 200
    drain_one()
    assert get(app, run)["trigger"]["outcome"]["code"] == "assignment_changed"
    assert connected_reader.item is None


def test_keyguard_requires_delegate_evidence():
    assert phone_readiness._keyguard("  Unrelated\n    showing=false") == {}
    parsed = phone_readiness._keyguard("KeyguardServiceDelegate\n  showing=true\n    showing=false\nOther\n  showing=false")
    assert parsed["showing"] == "true"


def test_recorded_control_requires_its_reviewed_app_before_assignment_and_dispatch(app, android):
    step = {"type":"tap_by_resource_id", "config":{"resource_id":"org.devicekit.reader:id/switch_profile",
                                                   "selector_version":6}}
    workflow = create(app, "Recorded profile control", steps=[step])
    early = preview(app, workflow)["readiness"]
    assert not early["ready"] and early["packages"] == {reader_action.READER: 2}
    assert "reviewed version 6" in " ".join(early["blockers"])
    android.version = 6
    assert commit(app, workflow, preview(app, workflow)).status_code == 200
    run = start(app, workflow)
    android.version = 5
    drain_one()
    result = get(app, run)
    assert result["status"] == "blocked" and not result["trigger"].get("effects")
    assert result["trigger"]["required_versions"] == {reader_action.READER: [6,6]}


def test_lock_after_reader_tap_records_uncertain_receipt(app, android, connected_reader, monkeypatch):
    workflow = flow(app)
    assert commit(app, workflow, preview(app, workflow)).status_code == 200
    tap = connected_reader.click
    def then_lock(timeout):
        tap(timeout)
        android.locked = True
    monkeypatch.setattr(connected_reader, "click", then_lock)
    run = start(app, workflow)
    drain_one()
    record = get(app, run)
    assert record["status"] == "failed" and record["review_state"] == "open"
    assert connected_reader.taps == ["field-notes"]
    assert record["trigger"]["effects"][0]["state"] == "unconfirmed"
