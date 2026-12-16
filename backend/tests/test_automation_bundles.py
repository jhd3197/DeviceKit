"""Transfer portable templates between workspaces, then run installed copies through the queue."""
import copy
import json
from pathlib import Path
import pytest

from test_automation_library import app, apply, call, Phone
from test_automation_screen import drain_one
from test_template_catalog import Host
from devicekit.services.screen_actions import READER


@pytest.mark.parametrize("slug", ["worker-check", "reader-save"])
def test_checked_in_packages_install_without_credentials(app, slug):
    path = Path(__file__).resolve().parents[2] / "examples" / "template-packages" / f"{slug}-r1.devicekit.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    _, imported = transfer(app, bundle, "local")
    inputs = {"1.item_id": "field-notes"} if slug == "reader-save" else {}
    flow = install(app, imported["id"], "local", inputs=inputs)
    headers = {"Workspace": "local"}
    sample = app.post(f"/automations/{flow}/simulate", json={"samples": {"s1": {"ports": {"out": True}}}}, headers=headers)
    assert sample.json["status"] == "completed"
    if slug == "worker-check":
        queued = app.post(f"/automations/{flow}/run", json={}, headers=headers).json
        drain_one()
        assert app.get("/automations/runs/"+queued["id"], headers=headers).json["status"] == "completed"


def transfer(app, bundle, workspace):
    headers = {"Workspace": workspace}
    plan = call(app, "import-bundle", {"bundle": bundle}, headers=headers)
    result = call(app, "import-bundle", {"bundle": bundle, "fingerprint": plan["fingerprint"], "commit": True}, headers=headers)
    return plan, result


def install(app, item, workspace, **bindings):
    headers = {"Workspace": workspace}
    args = {"item": item, **bindings}
    plan = call(app, "install", args, headers=headers)
    return call(app, "install", {**args, "commit": True, "fingerprint": plan["fingerprint"]}, headers=headers)["automation_id"]


def test_parent_package_pins_child_release_and_local_binding_across_workspaces(app):
    path = Path(__file__).resolve().parents[2] / "examples/template-packages/worker-check-r1.devicekit.json"
    worker = json.loads(path.read_text(encoding="utf-8"))
    _, original = transfer(app, worker, "author")
    child = install(app, original["id"], "author", device="original-phone")
    author = {"Workspace": "author"}
    graph = {"version": 1, "nodes": [{"id": "task", "type": "call-flow",
              "config": {"flowId": child, "inputs": "{}", "device_id": ""}}], "edges": []}
    parent = app.post("/automations", headers=author, json={"name": "Local task", "graph": graph}).json
    args = {"copy": parent["id"], "name": "Worker group"}
    preview = call(app, "save", args, headers=author)
    saved = call(app, "save", {**args, "commit": True, "fingerprint": preview["fingerprint"]}, headers=author)
    package = call(app, "export-bundle", {"item": saved["id"], "slug": "worker-group"}, headers=author)["bundle"]
    assert package == json.loads(path.with_name("worker-group-r1.devicekit.json").read_text(encoding="utf-8"))
    assert package["format"] == "devicekit-template/2" and "original-phone" not in json.dumps(package)
    assert child not in json.dumps(package) and package["recipe"]["graph"]["nodes"][0]["config"]["flowId"] == "child-1"
    _, imported = transfer(app, package, "home")
    home = {"Workspace": "home"}
    call(app, "install", {"item": imported["id"]}, 400, headers=home)
    call(app, "install", {"item": imported["id"], "child_bindings": {"child-1": child}}, 400, headers=home)
    _, worker_item = transfer(app, worker, "home")
    local = install(app, worker_item["id"], "home", device="home-phone")
    bindings = {"child_bindings": {"child-1": local}}
    call(app, "install", {"item": imported["id"], **bindings, "device": "other-phone"}, 400, headers=home)
    local_parent = install(app, imported["id"], "home", **bindings)
    doc = app.get("/automations/" + local_parent, headers=home).json
    assert doc["template_source"]["device"] == "home-phone"
    assert doc["graph"]["nodes"][0]["config"]["flowId"] == local
    run = app.post(f"/automations/{local_parent}/run", json={}, headers=home)
    assert run.status_code == 201, run.json
    # A queued run retains its reviewed executable. New admission checks the installed child again.
    assert app.put(f"/automations/{local}", json={"name": "Locally edited"}, headers=home).status_code == 200
    drain_one()
    record = app.get("/automations/runs/"+run.json["id"], headers=home).json
    assert record["status"] == "completed", record
    assert {p["slug"] for p in record["trigger"]["template_packages"]} == {"worker-group", "worker-check"}
    assert app.post(f"/automations/{local_parent}/run", json={}, headers=home).status_code == 409
    assert app.post(f"/automations/{parent['id']}/run", json={"device_id": "original-phone"}, headers=author).status_code == 201
    invalid = copy.deepcopy(package)
    invalid["recipe"]["children"]["child-2"] = invalid["recipe"]["children"]["child-1"]
    call(app, "import-bundle", {"bundle": invalid}, 400, headers=home)


def test_bundle_roundtrip_into_other_workspace_and_update(app, monkeypatch):
    monkeypatch.setattr(Host, "get_device", lambda _, d: Phone(d), raising=False)
    source = apply(app, "record", name="Saved marker", device="one", resource=READER+":id/saved")
    export = {"item": source["template"], "slug": "reader-saved"}
    package = call(app, "export-bundle", export)
    bundle = package["bundle"]
    assert source["id"] not in json.dumps(bundle) and '"one"' not in json.dumps(bundle)
    assert bundle["checks"]["check-1"]["fixtures"][0]["resources"] == {READER + ":id/saved": 1}
    plan, imported = transfer(app, bundle, "B")
    assert plan["layouts_verified"] == 1 and package["sha256"] == plan["origin"]["sha256"]
    assert transfer(app, bundle, "B")[1] == imported
    flow = install(app, imported["id"], "B", device="one")
    headers = {"Workspace": "B"}
    def run():
        response = app.post(f"/automations/{flow}/run", json={}, headers=headers)
        assert response.status_code == 201, response.json
        drain_one()
        return app.get("/automations/runs/"+response.json["id"], headers=headers).json
    first = run()
    assert first["status"] == "completed" and first["trigger"]["template_packages"][0]["slug"] == "reader-saved"
    apply(app, "record", device="two", item=source["id"], resource=READER+":id/saved_marker")
    new = call(app, "export-bundle", {**export, "release": 2})["bundle"]
    assert transfer(app, new, "B")[1] == {"id": imported["id"], "version": 2}
    assert run()["trigger"]["template_packages"][0]["release"] == 1
    assert install(app, imported["id"], "B", version=2, copy=flow, device="one") == flow
    assert run()["trigger"]["template_packages"][0]["release"] == 2
    assert install(app, imported["id"], "B", version=1, copy=flow, device="one") == flow
    assert run()["trigger"]["template_packages"][0]["release"] == 1
    collision = {**new, "release": 1}
    call(app, "import-bundle", {"bundle": collision}, 409, headers=headers)


@pytest.mark.parametrize("change", ["version", "archive"])
def test_driver_changed_after_queue_blocks_before_first_action(app, monkeypatch, change):
    seen = []
    spec = {"driver": {"slug": "sample-source", "version": "1.0", "permissions": ["network"]},
            "driver_build": "a"*64, "config": {}, "execution_target": "host", "execute": lambda *args: seen.append("called")}
    monkeypatch.setitem(Host._ext_step_types, "example_source", spec)
    doc = app.post("/automations", json={"name": "Host sample", "steps": [
        {"type": "example_source", "config": {}}]}).json
    item = apply(app, "save", copy=doc["id"], name="Example source")
    bundle = call(app, "export-bundle", {"item": item["id"], "slug": "example-source"})["bundle"]
    _, imported = transfer(app, bundle, "other")
    flow = install(app, imported["id"], "other")
    headers = {"Workspace": "other"}
    run = app.post(f"/automations/{flow}/run", json={}, headers=headers).json
    assert "id" in run, run
    replaced = {"driver": {**spec["driver"], "version": "1.1"}} if change == "version" else {"driver_build": "b"*64}
    monkeypatch.setitem(Host._ext_step_types, "example_source", {**spec, **replaced})
    drain_one()
    record = app.get("/automations/runs/"+run["id"], headers=headers).json
    assert record["status"] == "blocked" and record["trigger"]["outcome"]["code"] == "driver_changed" and not seen
    if change == "version":
        call(app, "import-bundle", {"bundle": bundle}, 400, headers=headers)


def test_only_classified_values_cross_the_boundary(app):
    doc = app.post("/automations", json={"name": "Tap", "steps": [{"type": "tap_by_text", "config": {"text": "LOCAL VALUE"}}]}).json
    saved = apply(app, "save", copy=doc["id"], name="Tap item")
    bundle = call(app, "export-bundle", {"item": saved["id"], "slug": "tap-item"})["bundle"]
    assert "LOCAL VALUE" not in json.dumps(bundle)
    for key in ("destination", "webhook_token", "source_path"):
        bad = {**bundle, key: "unclassified"}
        call(app, "import-bundle", {"bundle": bad}, 400)
    inline = copy.deepcopy(bundle)
    inline["recipe"]["steps"][0]["config"]["text"] = "LOCAL VALUE"
    call(app, "import-bundle", {"bundle": inline}, 400)
    assert not any(x["history"][0].get("origin") for x in app.get("/automations/library").json["items"])
