"""Capture a stable disposable frame, then retain only selector and version evidence."""
import base64
import io
import json

from PIL import Image
import pytest

from devicekit.services.screen_actions import READER
from test_automation_library import app, apply, call
from test_automation_screen import drain_one
from test_template_catalog import Host


class LayoutPhone:
    resource = READER + ":id/saved"
    frame_count = 0
    version = 2
    password = False
    def app_current(self):
        return {"package": READER}
    def dump_hierarchy(self):
        return (f'<hierarchy><node package="com.android.systemui" bounds="[0,0][120,16]"/>'
                f'<node package="{READER}" resource-id="{self.resource}" bounds="[12,30][112,70]" '
                f'text="Private headline" password="{str(self.password).lower()}"/></hierarchy>')
    def app_info(self, package):
        return {"versionCode": self.version}
    def window_size(self):
        return 120, 200
    def screenshot(self):
        self.frame_count += 1
        return Image.new("RGB", self.window_size(), "white")


@pytest.fixture
def phone(monkeypatch):
    device = LayoutPhone()
    monkeypatch.setattr(Host, "get_device", lambda _, d: device, raising=False)
    return device


def test_frame_geometry_masks_system_ui_and_is_never_saved(app, phone):
    response = app.post("/automations/library/inspect-layout", json={"device": "one"})
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    view = response.json
    assert view["screen"]["version_code"] == 2 and "Private headline" not in response.text
    assert view["layout"]["elements"] == [{"resource": phone.resource, "bounds": [12, 30, 112, 70]}]
    pix = Image.open(io.BytesIO(base64.b64decode(view["layout"]["image"].split(",")[1])))
    assert pix.getpixel((20, 4))[0] < 10 and pix.getpixel((20, 50))[0] > 245
    args = {"device": "one", "resource": phone.resource, "name": "Saved marker", "observation": view["fingerprint"]}
    phone.version = 3
    call(app, "record", args, 409)
    phone.version = 2
    added = apply(app, "record", **args)
    bundle = call(app, "export-bundle", {"item": added["template"], "slug": "reader-check"})["bundle"]
    assert bundle["checks"]["check-1"]["fixtures"][0]["version_code"] == 2
    stored = json.dumps(app.get("/automations/library").json)
    assert all(token not in stored for token in ["data:image", "bounds", "Private headline"])
    assert set(bundle["checks"]["check-1"]["fixtures"][0]) == {"package", "version_code", "resources"}


def test_password_screens_and_moving_screens_return_no_pixels(app, phone, monkeypatch):
    phone.password = True
    body = call(app, "inspect-layout", {"device": "one"}, 400)
    assert "image" not in body and phone.frame_count == 0
    phone.password = False
    capture = phone.screenshot
    def move():
        phone.resource = READER + ":id/different"
        return capture()
    monkeypatch.setattr(phone, "screenshot", move)
    body = call(app, "inspect-layout", {"device": "one"}, 400)
    assert "layout" not in body and "moved" in body["error"]


@pytest.mark.parametrize("graph", [True, False])
def test_failed_worker_check_identifies_missing_selector_and_app_version(app, phone, graph):
    item = apply(app, "record", name="Saved marker", device="one", resource=phone.resource)
    flow = item["automation_id"]
    if graph:
        doc = {"version": 1, "nodes": [{"id": "check", "type": "dk.screen_check",
               "config": {"action_id": item["id"]}}], "edges": []}
        flow = app.post("/automations", json={"name": "Graph check", "graph": doc}).json["id"]
    phone.resource = READER + ":id/new"
    phone.version = 3
    run = app.post(f"/automations/{flow}/run", json={"device_id": "one"}).json
    drain_one()
    record = app.get("/automations/runs/" + run["id"]).json
    assert record["status"] == "failed"
    step, = record["step_results"]
    assert step["check_id"] == item["id"] and step["revision"] == 1
    assert step["screen_evidence"]["matches"] == {READER + ":id/saved": 0}
    assert step["screen_evidence"]["version_code"] == 3 and "failure_screenshot" not in step
