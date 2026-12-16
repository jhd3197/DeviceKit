"""Android input dispatch is durable, redacted and never repeated after an ambiguous reply."""
import json
from types import SimpleNamespace
import pytest
from test_automation_screen import app, create, drain_one, fleet, get, start
from test_template_catalog import Host


@pytest.mark.parametrize("kind,config", [
    ("tap",{"x":1314,"y":2221}), ("tap_by_text",{"text":"private-control"}),
    ("tap_by_resource_id",{"resource_id":"private-control"}), ("type_text",{"text":"private-input"}),
    ("press_key",{"key":"enter"}), ("swipe",{"direction":"left","duration":317})])
def test_graph_lost_dispatch_reply_never_retries(app,fleet,monkeypatch,kind,config):
    observed = []
    def dropped(*args,**kw):
        receipt = get(app,run)["trigger"]["effects"][-1]
        assert receipt["state"] == "started"
        observed.append(receipt)
        raise TimeoutError("Reply lost after dispatch")
    for method in ("click","click_by_text","click_by_resource_id","press_action"):
        monkeypatch.setattr(Host,method,dropped,raising=False)
    monkeypatch.setattr(Host,"count_ui_matches",lambda *args,**kw:1,raising=False)
    monkeypatch.setattr(Host,"get_device",lambda *args:SimpleNamespace(info={},swipe=dropped,send_keys=dropped),raising=False)
    flow = create(app,"Android input",graph={"version":1,"nodes":[{"id":"t","type":"dk."+kind,"config":config,
                  "retry":{"count":3}}],"edges":[]})
    run = start(app,flow,device_id="usb")
    drain_one()
    row = get(app,run)
    assert len(observed) == 1 and row["status"] == "failed" and row["review_state"] == "open"
    effect, = row["trigger"]["effects"]
    assert effect["state"] == "unconfirmed" and effect["action"] == kind
    assert all(str(v) not in json.dumps({k:v for k,v in effect.items() if not k.endswith("_at")})
               for v in config.values())


def test_missing_target_then_acknowledged_input(app,fleet,monkeypatch):
    present = []
    calls = []
    monkeypatch.setattr(Host,"count_ui_matches",lambda *args,**kwargs:len(present),raising=False)
    monkeypatch.setattr(Host,"click_by_text",lambda *args:calls.append(True),raising=False)
    flow = create(app,"Known button",steps=[{"type":"tap_by_text","config":{"text":"Example"}}])
    absent = start(app,flow,device_id="usb")
    drain_one()
    first = get(app,absent)
    assert first["status"] == "failed" and not first["trigger"].get("effects") and not calls
    present.append(True)
    acknowledged = start(app,flow,device_id="usb")
    drain_one()
    second = get(app,acknowledged)
    assert second["status"] == "completed" and calls == [True]
    effect, = second["trigger"]["effects"]
    assert effect["state"] == "acknowledged" and effect["action"] == "tap_by_text"
    assert not second["review_state"]


@pytest.mark.parametrize("kind,config", [("tap_by_text",{"text":"Save"}),("tap_by_resource_id",{"resource_id":"org.devicekit.reader:id/row"})])
def test_duplicate_controls_block_rehearsal_and_live_before_dispatch(app,fleet,monkeypatch,kind,config):
    monkeypatch.setattr(Host,"count_ui_matches",lambda *args,**kwargs:2,raising=False)
    def forbidden(*args):
        pytest.fail("Ambiguous selector dispatched a tap")
    monkeypatch.setattr(Host,"click_by_text",forbidden,raising=False)
    monkeypatch.setattr(Host,"click_by_resource_id",forbidden,raising=False)
    flow = create(app,"Repeated row",steps=[{"type":kind,"config":config}])
    path = "/automations/"+flow+"/rehearsal"
    preview = app.post(path,json={"device_id":"usb"}).json
    rehearsal = app.post(path,json={"device_id":"usb","fingerprint":preview["fingerprint"],"commit":True}).json["id"]
    drain_one()
    live = start(app,flow,device_id="usb")
    drain_one()
    for key in (rehearsal,live):
        result = get(app,key)
        assert result["status"] == "blocked" and result["trigger"]["outcome"]["code"] == "selector_ambiguous"
        assert not result["trigger"].get("effects") and not result["review_state"]
