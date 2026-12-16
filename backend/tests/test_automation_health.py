"""The health and Reader smoke templates produce structured results through the worker."""
import pytest

from devicekit.services import action_results
from devicekit.services.phone_readiness import health_report
from devicekit.services.run_outcomes import BlockRun
from test_automation_reader import connected_reader
from test_automation_screen import drain_one
from test_template_catalog import app, Host


def create_run(api, slug):
    url = "/automations/templates/" + slug
    preview = api.post(url + "/preview", json={}).json
    assert not preview["blockers"]
    flow = api.post(url + "/install", json={"fingerprint": preview["fingerprint"]}).json["id"]
    queued = api.post(f"/automations/{flow}/run", json={"device_id": "phone"}).json
    drain_one()
    return api.get("/automations/runs/" + queued["id"]).json


def test_smoke_observes_both_states_without_saving(app, connected_reader):
    blocked = create_run(app, "reader-saved-smoke")
    assert blocked["status"] == "blocked" and blocked["trigger"]["outcome"]["code"] == "reader_item_unsaved"
    assert not blocked["trigger"].get("effects") and not connected_reader.taps
    connected_reader.saved.add("field-notes")
    saved = create_run(app, "reader-saved-smoke")
    assert saved["status"] == "completed" and saved["step_results"][0]["result"]["after"] == "saved"
    assert not connected_reader.taps and not saved["trigger"].get("effects")
    groups = app.get("/automations/action-health?mode=live").json["groups"]
    group, = [g for g in groups if g["action"] == "reader_check_saved"]
    assert group["counts"] == {"failed":1,"verified":1} and group["last_failure_run_id"] == blocked["id"]
    assert group["reasons"] == {"Required state absent":1}


@pytest.mark.parametrize("battery,pct,charging,temp", [
    ("level: 4\nscale: 5\nstatus: 2\ntemperature: 287", 80, True, 28.7),
    ("level: 11\nscale: 10\nstatus: 3", None, False, None),
    ("", None, None, None),
])
def test_health_reports_unknown_and_locked_without_private_details(app, monkeypatch, battery, pct, charging, temp):
    connection = ("unique-private-device", "42")
    monkeypatch.setattr(Host, "screen_connection", lambda self, device: connection, raising=False)
    def shell(self, cmd):
        assert cmd[:3] == ["-t", "42", "shell"]
        return {"am get-current-user": "0", "dumpsys user": "UserInfo{0:Owner:0} serialNo=95",
                "dumpsys activity activities": "topResumedActivity=ActivityRecord{a u0 private.example/.Reader}",
                "dumpsys window policy": "KeyguardServiceDelegate\n  showing=true\n  screenState=SCREEN_STATE_OFF",
                "df -k /data": "/dev/dm-1 100 40 60 40% /data/user/0", "dumpsys battery": battery}[" ".join(cmd[3:])]
    monkeypatch.setattr(Host, "run_adb_command", shell, raising=False)
    done = create_run(app, "device-health-report")
    assert done["status"] == "completed"
    assert done["step_results"][0]["result"] == {"battery_percent": pct, "charging": charging, "temperature_c": temp,
        "free_bytes": 61440, "awake": False, "locked": True, "foreground_confirmed": True, "ready": False}
    assert not done["trigger"].get("effects")


def test_output_contracts_reject_invalid_fields_without_revealing_value():
    schema = action_results.record({"count": "integer", "ready": ["boolean", "null"]})
    action_results.check_schema(schema)
    assert action_results.validate(schema, {"count": 0, "ready": None}) == {"count": 0, "ready": None}
    for invalid in [{"count": True, "ready": False}, {"count": 1}, {"count": 1, "ready": None, "secret": "private"}]:
        with pytest.raises(BlockRun) as error:
            action_results.validate(schema, invalid)
        assert error.value.code == "action_output_invalid" and "private" not in str(error.value)
    with pytest.raises(ValueError):
        action_results.check_schema({**schema, "$ref": "https://example.invalid/schema"})
    with pytest.raises(BlockRun) as error:
        health_report(type("Offline", (), {"screen_connection": lambda *_: None})(), {}, "phone")
    assert error.value.code == "phone_disconnected"
