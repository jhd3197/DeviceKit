"""Run the public workflow routes through workers with controllable phone connections."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from devicekit.jobs.consumer import JobConsumer
from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG
from devicekit.queue_bus.service import QueueBusService
from devicekit.db import session_scope
from devicekit.models.automation import ScreenReservation
from test_template_catalog import app, Host


@pytest.fixture
def fleet(monkeypatch):
    online = {"usb": ("physical-A", "1"), "wifi": ("physical-A", "2"), "other": ("physical-B", "3")}
    monkeypatch.setattr(Host, "get_connected_devices", lambda self: list(online), raising=False)
    monkeypatch.setattr(Host, "screen_connection", lambda self, device: online.get(device), raising=False)
    monkeypatch.setattr(Host, "reader_installed", lambda self, device: device in ("usb","wifi"), raising=False)
    return online


def create(app, name, **definition):
    response = app.post("/automations", json={"name": name, **definition})
    assert response.status_code == 201, response.json
    return response.json["id"]


def start(app, workflow, **opts):
    response = app.post("/automations/" + workflow + "/run", json=opts)
    assert response.status_code == 201, response.json
    return response.json["id"]


def drain_one():
    msg, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG, max_messages=1)
    JobConsumer().process_message(msg)


def get(app, run):
    return app.get("/automations/runs/" + run).json


def test_assignment_filters_apps_aliases_and_wrong_targets(app, fleet):
    id_ = create(app, "Reader", steps=[{"type":"reader_ensure_saved","config":{"item_id":"reading-list"}}])
    url = "/automations/library/assign-phone"
    assert app.post(url,json={"copy":id_, "mode":"fixed","device":"other"}).status_code == 409
    result = app.post(url,json={"copy":id_,"mode":"auto"})
    assert result.json["assignment"] == {"device":"usb","identity":"physical-A"}
    assert app.post(f"/automations/{id_}/run",json={"device_id":"other"}).status_code == 409
    run = start(app,id_)
    del fleet["usb"]
    drain_one()
    record = get(app,run)
    assert record["status"] == "failed" and record["trigger"]["screen"]["outcome"] == "disconnected"
    assert record["device_id"] == "usb" and not record["trigger"]["needs_review"]
    fleet["usb"] = ("new physical device", "9")
    run = start(app,id_)
    drain_one()
    assert get(app,run)["status"] == "failed"
    wait = create(app,"Wait",steps=[{"type":"wait","config":{"delay":1}}])
    assert app.post(url,json={"copy":wait,"mode":"auto"}).status_code == 409


def test_screen_waits_for_alias_but_another_phone_runs(app, fleet, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def hold(client, config, device):
        entered.set()
        assert release.wait(10)
    monkeypatch.setitem(Host._ext_step_types, "hold_screen", {"execute":hold})
    holder = create(app,"Holder",steps=[{"type":"hold_screen","config":{}}])
    # The graph takes its screen from a node override, independently of its run-level target.
    graph = {"version":1, "meta":{}, "edges":[], "nodes":[
        {"id":"g","type":"dk.wait","config":{"delay":1,"device_id":"wifi"}}]}
    follower = create(app,"Graph",graph=graph)
    independent = create(app,"Other",steps=[{"type":"wait","config":{"delay":1}}])
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = start(app,holder,device_id="usb")
        owner = pool.submit(drain_one)
        assert entered.wait(5)
        try:
            second = start(app,follower)
            waiter = pool.submit(drain_one)
            for _ in range(150):
                if get(app,second)["trigger"].get("screen",{}).get("waiting_for") == first:
                    break
                time.sleep(.02)
            else:
                pytest.fail("graph failed to wait for the linear owner")
            third = start(app,independent,device_id="other")
            pool.submit(drain_one).result(4)
            assert get(app,third)["status"] == "completed"
            with session_scope() as s:
                assert s.query(ScreenReservation).one().run_id == first
        finally:
            release.set()
        owner.result(5)
        waiter.result(5)
    assert get(app,first)["status"] == get(app,second)["status"] == "completed"
    with session_scope() as s:
        assert s.query(ScreenReservation).count() == 0


def test_disconnect_after_possible_effect_is_terminal_even_with_graph_retries(app, fleet, monkeypatch):
    calls = []
    def lose_connection(client, config, device):
        calls.append(device)
        fleet[device] = ("physical-A","new generation")
        raise RuntimeError("USB connection lost after tap")
    monkeypatch.setitem(Host._ext_step_types,"change_screen",{"execute":lose_connection})
    graph = {"version":1,"meta":{},"edges":[],"nodes":[
        {"id":"g","type":"dk.change_screen","config":{},"retry":{"count":2}}]}
    flow = create(app,"Disconnect",graph=graph)
    run = start(app,flow,device_id="usb")
    drain_one()
    result = get(app,run)
    assert calls == ["usb"]
    assert result["status"] == "failed" and result["trigger"]["needs_review"]
    assert result["trigger"]["screen"]["state"] == "released"
    assert result["step_results"][0]["status"] == "failed"
    # A new run can claim the same screen after the replacement transport is stable.
    monkeypatch.setitem(Host._ext_step_types, "change_screen", {"execute":lambda *args: "verified"})
    recovery = start(app, flow, device_id="usb")
    drain_one()
    assert get(app, recovery)["status"] == "completed"
    assert get(app, run)["status"] == "failed"
