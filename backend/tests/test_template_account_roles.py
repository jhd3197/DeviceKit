"""A portable account requirement survives export, clone, installation and trigger activation."""
import json

from test_automation_bundles import transfer, install
from test_automation_library import call
from test_automation_readiness import android
from test_automation_reader import connected_reader
from test_automation_screen import app, drain_one, fleet
from test_reader_accounts import account_phone, bound, ROUTE


def test_export_install_and_enforce_local_reader_profile(app, account_phone, connected_reader):
    flow, private = bound(app, "Private source alias")
    raw = app.get(f"/automations/{flow}/export").json
    assert raw["account_role"] == "reader-profile"
    cloned = app.post(f"/automations/{flow}/clone", json={}).json
    imported = app.post("/automations/import", json=raw).json
    for copy in (cloned, imported):
        assert copy["account_role"] == "reader-profile" and not copy["phone_assignment"]
        assert app.post(f"/automations/{copy['id']}/run", json={"device_id":"usb"}).status_code == 409

    args = {"copy":flow, "name":"Save in Reader profile"}
    review = call(app, "save", args)
    local = call(app, "save", {**args, "commit":True, "fingerprint":review["fingerprint"]})
    package = call(app, "export-bundle", {"item":local["id"], "slug":"reader-profile-save"})["bundle"]
    assert package["format"] == "devicekit-template/5" and package["recipe"]["account_role"] == "reader-profile"
    assert all(value not in json.dumps(package) for value in (private["name"], private["id"], account_phone.active))
    _, received = transfer(app, package, "new")
    target = install(app, received["id"], "new", inputs={"1.item_id":"field-notes"})
    headers = {"Workspace":"new"}
    url = "/automations/"+target
    assert app.get(url+"/activation", headers=headers).json["blocker"]
    assert app.post(url+"/rehearsal",json={},headers=headers).status_code == 409
    assert app.post(url+"/run",json={"device_id":"usb"},headers=headers).status_code == 409
    options = {"copy":target, "mode":"fixed", "device":"usb"}
    report = call(app, "phone-readiness", options, headers=headers)
    call(app,"assign-phone",{**options,"fingerprint":report["fingerprint"]},headers=headers)
    assert app.post(url+"/run",json={},headers=headers).status_code == 409
    alias = {"copy":target,"name":"Destination reading account"}
    check = app.post(ROUTE, json={**alias,"mode":"inspect"}, headers=headers).json
    assigned = app.post(ROUTE, json={**alias,"mode":"bind","fingerprint":check["fingerprint"]},headers=headers).json
    assert assigned["assignment"]["app_account"]["id"] != private["id"]
    queued = app.post(url+"/run",json={},headers=headers).json
    drain_one()
    assert app.get("/automations/runs/"+queued["id"], headers=headers).json["status"] == "completed"
    assert connected_reader.taps == ["field-notes"]
