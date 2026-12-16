"""Teach a click on an owned sample control, rehearse it, and replay with a guarded selector."""
import uuid

from test_automation_approvals import ADMIN, api
from test_automation_screen import app, drain_one, fleet, get
from test_automation_screen_picker import LayoutPhone
from test_template_catalog import Host


class Controls(LayoutPhone):
    duplicate = password = covered = disabled = False
    def dump_hierarchy(self):
        control = (f'<node package="org.devicekit.reader" resource-id="{self.resource}" enabled="{str(not self.disabled).lower()}" '
                   f'clickable="true" bounds="[10,25][110,70]" password="{str(self.password).lower()}" text="private book"/>')
        overlay = '<node package="com.android.systemui" bounds="[0,0][110,95]"/>' if self.covered else ""
        return "<hierarchy>"+control+(control if self.duplicate else "")+overlay+"</hierarchy>"


def setup(api, monkeypatch):
    phone, taps = Controls(), []
    monkeypatch.setattr(Host,"get_device",lambda *_:phone,raising=False)
    monkeypatch.setattr(Host,"click_by_resource_id",lambda _,rid,dev:taps.append((dev,rid)),raising=False)
    monkeypatch.setattr(Host,"click",lambda _,x,y,dev:taps.append((dev,x,y)),raising=False)
    session = api.post("/automations/record/start",headers=ADMIN,json={"device_id":"usb","semantic":True})
    assert session.status_code == 201 and "_connection" not in session.json
    key = session.json["id"]
    data = {"device_id":"usb","x":20,"y":40,"request_id":str(uuid.uuid4()),"mode":"resource"}
    return phone, taps, key, data


def test_record_rehearse_replay_and_retry_finish(api, fleet, monkeypatch):
    phone, taps, key, data = setup(api,monkeypatch)
    path = "/automations/record/"+key+"/tap"
    assert api.post(path,headers={**ADMIN,"Workspace":"other"},json=data).status_code == 404
    assert api.post(path,headers={"Actor":"another"},json=data).status_code == 404
    assert api.post(path,headers=ADMIN,json={**data,"device_id":"other"}).status_code == 409
    result = api.post(path,headers=ADMIN,json=data)
    assert result.status_code == 200 and result.json == {"count":1,"type":"tap_by_resource_id"}
    assert api.post(path,headers=ADMIN,json=data).json == result.json
    assert api.post(path,headers=ADMIN,json={**data,"x":21}).status_code == 409
    assert taps == [("usb",phone.resource)]
    finish = {"session_id":key,"save_as":"Recorded shelf control"}
    flow = api.post("/automations/record/stop",headers=ADMIN,json=finish).json["automation_id"]
    assert api.post("/automations/record/stop",headers=ADMIN,json=finish).json["automation_id"] == flow
    assert api.post("/automations/record/stop",headers={"Actor":"another"},json=finish).status_code == 404
    draft = api.get("/automations/"+flow).json
    step, = draft["steps"]
    assert step["config"] == {"resource_id":phone.resource,"selector_version":2} and "private book" not in str(draft)
    path = "/automations/"+flow+"/rehearsal"
    plan = api.post(path,json={"device_id":"usb"}).json
    tested = api.post(path,json={"device_id":"usb","commit":True,"fingerprint":plan["fingerprint"]}).json["id"]
    drain_one()
    assert get(api,tested)["status"] == "completed" and len(taps) == 1
    live = api.post("/automations/"+flow+"/run",json={"device_id":"usb"}).json["id"]
    drain_one()
    assert get(api,live)["status"] == "completed" and taps == [("usb",phone.resource)]*2
    phone.version += 1
    changed = api.post("/automations/"+flow+"/run",json={"device_id":"usb"}).json["id"]
    drain_one()
    assert get(api,changed)["trigger"]["outcome"]["code"] == "selector_changed" and len(taps) == 2


def test_ambiguous_password_and_overlay_require_operator_and_reconnect_stops_session(api, fleet, monkeypatch):
    phone, taps, key, data = setup(api,monkeypatch)
    path = "/automations/record/"+key+"/tap"
    for attr in ("duplicate","password","covered","disabled"):
        setattr(phone,attr,True)
        assert api.post(path,json=data,headers=ADMIN).status_code == 400
        setattr(phone,attr,False)
    assert not taps
    assert api.post(path,json={**data,"mode":"coordinates"},headers=ADMIN).json["type"] == "tap"
    assert taps == [("usb",20,40)]
    fleet["usb"] = ("physical-A","replacement")
    assert api.post(path,json={**data,"request_id":str(uuid.uuid4())},headers=ADMIN).status_code == 409
    result = api.post("/automations/record/stop",headers=ADMIN,json={"session_id":key}).json
    assert result["steps"][0]["config"] == {"x":20,"y":40}


def test_recording_package_keeps_its_control_and_version_in_another_workspace(api, fleet, monkeypatch):
    import copy
    import json
    from test_automation_bundles import transfer, install
    from test_automation_library import apply, call
    phone, taps, session, data = setup(api, monkeypatch)
    assert api.post("/automations/record/"+session+"/tap",json=data,headers=ADMIN).status_code == 200
    saved = api.post("/automations/record/stop",json={"session_id":session,"save_as":"Private recording"},headers=ADMIN).json
    item = apply(api,"save",copy=saved["automation_id"],name="Open saved item")
    bundle = call(api,"export-bundle",{"item":item["id"],"slug":"recorded-control"})["bundle"]
    assert bundle["format"] == "devicekit-template/8" and bundle["recipe"]["inputs"] == {}
    assert all(s not in json.dumps(bundle) for s in (session, "private book", "Private recording", "physical-A", "usb"))
    preview, imported = transfer(api,bundle,"other")
    assert preview["recorded_controls"] == [{"step":"s1","resource":phone.resource,"version_code":2}]
    for field, value in (("selector_version",True),("resource_id","private book")):
        broken = copy.deepcopy(bundle)
        broken["recipe"]["steps"][0]["config"][field] = value
        call(api,"import-bundle",{"bundle":broken},400,headers={"Workspace":"other"})
    call(api,"import-bundle",{"bundle":{**bundle,"format":"devicekit-template/1"}},400,headers={"Workspace":"other"})
    key = install(api, imported["id"], "other", device="usb")
    headers = {"Workspace":"other"}
    def execute():
        run = api.post("/automations/"+key+"/run",json={},headers=headers)
        assert run.status_code < 300, run.json
        drain_one()
        return api.get("/automations/runs/"+run.json["id"],headers=headers).json
    assert execute()["status"] == "completed" and len(taps) == 2
    for condition in ("disabled","covered","duplicate"):
        setattr(phone,condition,True)
        assert execute()["trigger"]["outcome"]["code"] == "selector_changed" and len(taps) == 2
        setattr(phone,condition,False)
    phone.version = 3
    assert execute()["trigger"]["outcome"]["code"] == "selector_changed" and len(taps) == 2
