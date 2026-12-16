"""An imported template carries selected, executable test cases across workspaces."""
import copy
import json

from test_automation_library import app, call
from test_automation_bundles import install, transfer


def workflow(api, workspace, *, key="private-step-id"):
    response = api.post("/automations", headers={"Workspace":workspace}, json={"name":"Worker",
                        "steps":[{"id":key, "type":"reader_ensure_saved", "config":{"item_id":"private-original"}}]})
    assert response.status_code == 201, response.json
    return response.json["id"]


def save(api, flow, owner, name, data):
    result = api.post(f"/automations/{flow}/samples", headers={"Workspace":owner}, json={"name":name, **data})
    assert result.status_code == 201, result.json
    return result.json["id"]


def test_package_transfers_only_selected_cases_rechecks_and_preserves_immutable_history(app):
    owner, receiver = {"Workspace":"author"}, {"Workspace":"reader"}
    flow = workflow(app, "author")
    scenario = {"samples":{"private-step-id":{"ports":{"out":{"saved":True}}}}}
    selected = save(app, flow, "author", "Already saved", scenario)
    save(app, flow, "author", "Private scenario", {"samples":{"private-step-id":{"ports":{"out":"private note"}}}})
    args = {"copy":flow, "name":"Worker check", "case_ids":[selected]}
    review = call(app, "save", args, headers=owner)
    item = call(app, "save", {**args, "commit":True, "fingerprint":review["fingerprint"]}, headers=owner)
    package = call(app, "export-bundle", {"item":item["id"], "slug":"worker-with-cases"}, headers=owner)["bundle"]
    assert package["format"] == "devicekit-template/4"
    assert list(package["cases"][0]["scenario"]["samples"]) == ["s1"]
    assert all(text not in json.dumps(package) for text in ("private-step-id","private note",selected,flow))
    preview, imported = transfer(app, package, "reader")
    assert preview["cases_verified"] == ["Already saved"]
    installed = install(app, imported["id"], "reader", inputs={"1.item_id":"field-notes"})
    case, = app.get(f"/automations/{installed}/samples", headers=receiver).json["cases"]
    replay = app.post(f"/automations/{installed}/simulate", headers=receiver, json={"case_id":case["id"]})
    assert replay.json["comparison"]["matches"] and replay.json["status"] == "completed"
    assert app.get(f"/automations/{installed}/samples/{case['id']}", headers=owner).status_code == 404
    tampered = copy.deepcopy(package)
    tampered["cases"][0]["scenario"]["samples"]["s1"]["ports"]["out"]["saved"] = False
    failure = call(app, "import-bundle", {"bundle":tampered}, status=400, headers=receiver)
    assert "Regression case failed" in failure["error"]
    assert install(app, imported["id"], "reader", inputs={"1.item_id":"field-notes"}) == installed
    assert len(app.get(f"/automations/{installed}/samples", headers=receiver).json["cases"]) == 1


def test_private_and_foreign_cases_cannot_enter_portable_recipe(app):
    flow = workflow(app, "author")
    saved = save(app, flow, "author", "Private", {"samples":{"private-step-id":{"ports":{"out":{"token":"private"}}}}})
    args = {"copy":flow, "name":"Worker", "case_ids":[saved]}
    assert "private" in call(app, "save", args, status=400, headers={"Workspace":"author"})["error"]
    other = workflow(app, "other")
    assert "belonging" in call(app, "save", {**args, "copy":other}, status=400, headers={"Workspace":"other"})["error"]
