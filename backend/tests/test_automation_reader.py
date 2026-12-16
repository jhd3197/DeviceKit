"""Exercise both conditional paths through the catalog, queue and result API."""
from ast import literal_eval
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

from devicekit.jobs.consumer import JobConsumer
from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG
from devicekit.mixins.device_lock import DeviceLockMixin
from devicekit.queue_bus.service import QueueBusService
from devicekit.services import reader_action as reader
from test_template_catalog import Host, app


class ReaderPhone:
    def __init__(self):
        self.item = None
        self.saved = set()
        self.taps = []
        self.button = reader.DEFAULT_BUTTON

    def shell(self, args, timeout):
        assert args[:-1] == ["am", "start", "-W", "-n", reader.ACTIVITY, "--es", "item_id"]
        self.item = args[-1]
        return SimpleNamespace(exit_code=0, output="Status: ok")

    def app_current(self):
        return {"package": reader.READER}

    def dump_hierarchy(self):
        root = ET.Element("hierarchy")
        def node(key, **props):
            ET.SubElement(root, "node", {"package": reader.READER,
                          "resource-id": reader.PREFIX + key, **props})
        node("item_key", text=self.item)
        if self.item in self.saved:
            node("saved")
        else:
            node(self.button.removeprefix(reader.PREFIX), clickable="true", enabled="true",
                 **{"content-desc": "Save " + self.item})
        return ET.tostring(root, encoding="unicode")

    def __call__(self, **selector):
        assert selector == {"packageName": reader.READER, "resourceId": self.button,
                            "description": "Save " + self.item, "clickable": True, "enabled": True}
        return self

    def click(self, timeout):
        self.taps.append(self.item)
        self.saved.add(self.item)


@pytest.fixture
def connected_reader(monkeypatch):
    phone = ReaderPhone()
    locks = DeviceLockMixin()
    monkeypatch.setattr(Host, "get_device", lambda self, device: phone, raising=False)
    for method in ("acquire_device_lock", "release_device_lock"):
        monkeypatch.setattr(Host, method, getattr(locks, method), raising=False)
    return phone


def test_install_and_run_twice(app, connected_reader):
    phone = connected_reader
    url = "/automations/templates/reader-save-item"
    options = {"inputs": {"item_id": "reading-list"}}
    plan = app.post(url + "/preview", json=options).json
    assert not plan["remote_eligible"] and not plan["blockers"]
    assert app.post(url + "/preview", json={"inputs": {"item_id": "missing"}}).status_code == 400
    installed = app.post(url + "/install", json={**options, "fingerprint": plan["fingerprint"]})
    for before in ("unsaved", "saved"):
        run = app.post(f"/automations/{installed.json['id']}/run", json={"device_id": "test-phone"})
        msg, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
        JobConsumer().process_message(msg)
        result = app.get("/automations/runs/" + run.json["id"]).json
        assert result["status"] == "completed"
        assert literal_eval(result["step_results"][0]["output"]) == {
            "item_id": "reading-list", "before": before, "after": "saved",
            "save_taps": int(before == "unsaved"), "action_revision": 1}
        assert phone.saved == {"reading-list"}
        assert phone.taps == ["reading-list"]
        effects = result["trigger"].get("effects", [])
        assert [e["state"] for e in effects] == (["confirmed"] if before == "unsaved" else [])


def test_lost_confirmation_opens_one_review_and_prevents_graph_retry(app, connected_reader, monkeypatch):
    phone = connected_reader
    def lose_response(timeout):
        phone.saved.add(phone.item)
        phone.taps.append(phone.item)
        raise TimeoutError("Lost the click response.")
    monkeypatch.setattr(phone, "click", lose_response)
    graph = {"version": 1, "nodes": [{"id": "save", "type": "dk.reader_ensure_saved",
             "config": {"item_id": "reading-list"}, "retry": {"count": 2}}], "edges": [], "meta": {}}
    workflow = app.post("/automations", json={"name": "Save item", "graph": graph}).json
    run = app.post(f"/automations/{workflow['id']}/run", json={"device_id": "phone"}).json
    msg, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
    JobConsumer().process_message(msg)
    result = app.get("/automations/runs/" + run["id"]).json
    effect, = result["trigger"]["effects"]
    assert effect["state"] == "unconfirmed" and effect["item"] == "reading-list"
    assert result["status"] == "failed" and result["review_state"] == "open"
    group, = app.get("/automations/action-health").json["groups"]
    assert group["counts"] == {"unconfirmed": 1} and group["last_failure_run_id"] == run["id"]
    assert app.get("/automations/run-reviews").json["count"] == 1
    assert phone.taps == ["reading-list"]


def test_wrong_item_ambiguous_state_and_unconfirmed_save(monkeypatch):
    phone = ReaderPhone()
    phone.item = "reading-list"
    assert reader._read_screen(phone)[0] == "reading-list"
    xml = phone.dump_hierarchy().replace("</hierarchy>",
        f'<node package="{reader.READER}" resource-id="{reader.PREFIX}saved"/></hierarchy>')
    with monkeypatch.context() as change:
        change.setattr(phone, "dump_hierarchy", lambda: xml)
        with pytest.raises(ValueError, match="conflicting"):
            reader._button(reader._read_screen(phone), [reader.DEFAULT_BUTTON])

    host = DeviceLockMixin()
    host.get_device = lambda _: phone
    monkeypatch.setattr(phone, "click", lambda timeout: phone.taps.append(phone.item))
    from itertools import count
    clock = count(0, 6)
    monkeypatch.setattr(reader, "time", SimpleNamespace(monotonic=clock.__next__, sleep=lambda _: None))
    with pytest.raises(ValueError, match="verify the saved state"):
        reader.ensure_saved(host, {"item_id": phone.item}, "test-phone")
    assert phone.taps == ["reading-list"] and not host.get_device_lock_status("test-phone")


def test_one_repair_preserves_workflows_and_queued_versions(app, connected_reader):
    phone = connected_reader
    definitions = {}
    for item in reader.ITEMS:
        url = "/automations/templates/reader-save-item"
        options = {"inputs": {"item_id": item}}
        plan = app.post(url + "/preview", json=options).json
        installed = app.post(url + "/install", json={**options, "fingerprint": plan["fingerprint"]})
        id_ = installed.json["id"]
        definitions[id_] = app.get("/automations/" + id_).json

    def queue(id_):
        return app.post(f"/automations/{id_}/run", json={"device_id": "phone"}).json["id"]

    def consume(run):
        msg, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
        JobConsumer().process_message(msg)
        return app.get("/automations/runs/" + run).json

    pending = queue(next(iter(definitions)))
    phone.item = "field-notes"
    phone.button = reader.PREFIX + "bookmark_item"
    url = "/automations/library/repair-reader"
    options = {"device": "phone"}
    preview = app.post(url, json=options).json
    assert {flow["id"] for flow in preview["affected"]} == definitions.keys()
    assert preview["before"] == [reader.DEFAULT_BUTTON]
    assert preview["after"] == [reader.DEFAULT_BUTTON, phone.button]
    commit = {**options, "fingerprint": preview["fingerprint"], "commit": True}
    phone.item = "reading-list"
    assert app.post(url, json=commit).status_code == 409
    phone.item = "field-notes"
    assert app.post(url, json=commit).json["version"] == 2
    assert app.post(url, json=commit).status_code >= 400
    assert consume(pending)["status"] == "failed" and not phone.taps
    for id_, original in definitions.items():
        result = consume(queue(id_))
        assert result["status"] == "completed"
        output = literal_eval(result["step_results"][0]["output"])
        assert output["action_revision"] == 2 and output["save_taps"] == 1
        assert app.get("/automations/" + id_).json == original
        phone.button = reader.DEFAULT_BUTTON  # Second phone layout still uses the original ID.
    assert phone.taps == list(reader.ITEMS)
