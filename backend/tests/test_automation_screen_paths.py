"""Manual controls and SDK drivers contend with real queued workflow runs."""
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from flask import Flask

import devicekit_sdk
from devicekit.db import session_scope
from devicekit.models.automation import ScreenReservation
from devicekit.routes import device_control
from devicekit.services.workflow_screen import clear_interrupted, external_screen
from devicekit_sdk.appdriver import AppDriver, AppDriverError, VersionAdapter
from test_automation_screen import app, create, drain_one, fleet, get, start
from test_template_catalog import Host


def manual_client(host):
    server = Flask(__name__)
    server.register_blueprint(device_control.make_blueprint(host, SimpleNamespace(limit=lambda _: lambda f: f)))
    return server.test_client()


def test_all_manual_controls_refuse_busy_alias_and_sdk_respects_owner(app, fleet, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def hold(client, config, device):
        entered.set()
        assert release.wait(10)
    calls = []
    monkeypatch.setitem(Host._ext_step_types, "hold", {"execute": hold})
    host = Host()
    host.click = lambda x, y, dev: calls.append(dev)
    host.log_activity = lambda *args: None
    http = manual_client(host)
    flow = create(app, "Owner", steps=[{"type": "hold", "config": {}}])
    run = start(app, flow, device_id="usb")
    monkeypatch.setattr(devicekit_sdk, "_host", host)
    monkeypatch.setattr(devicekit_sdk, "require_permission", lambda *args: None)
    driver = AppDriver("sample", "sample.package", {"open": [VersionAdapter("*", [lambda ctx: calls.append(ctx.device_id)])]})
    monkeypatch.setattr(driver, "check_version", lambda *args, **kwargs: "1.0")
    with ThreadPoolExecutor() as pool:
        worker = pool.submit(drain_one)
        try:
            assert entered.wait(5)
            for path in ("adb", "reboot", "tap", "press", "swipe"):
                assert http.post("/devices/wifi/" + path, json={}).status_code == 409
            with pytest.raises(AppDriverError, match="reserved"):
                driver.run("open", "wifi")
            assert http.post("/devices/other/tap", json={"x": 2, "y": 3}).status_code == 200
            assert calls == ["other"]
        finally:
            release.set()
        worker.result(5)
    assert get(app, run)["status"] == "completed"
    assert http.post("/devices/wifi/tap", json={"x": 2, "y": 3}).status_code == 200


def test_sdk_checks_transport_between_steps_and_releases_on_failure(app, fleet, monkeypatch):
    host = Host()
    monkeypatch.setattr(devicekit_sdk, "_host", host)
    monkeypatch.setattr(devicekit_sdk, "require_permission", lambda *args: None)
    calls = []
    def reconnect(ctx):
        calls.append("reconnect")
        fleet["usb"] = ("physical-A", "2")
    def unexpected(ctx):
        calls.append("wrong connection")
    driver = AppDriver("sample", "org.example.reader", {"open": [VersionAdapter("*", [reconnect, unexpected])]})
    monkeypatch.setattr(driver, "check_version", lambda *args, **kwargs: "1.0")
    with pytest.raises(AppDriverError, match="connection changed"):
        driver.run("open", "usb")
    assert calls == ["reconnect"]
    with session_scope() as s:
        assert s.query(ScreenReservation).count() == 0


def test_agent_heartbeat_alone_cannot_reserve_an_adb_screen(app, fleet):
    import time
    host = Host()
    host._agent_device_states = {"survey-only": {"online": True, "last_heartbeat": time.time()}}
    response = manual_client(host).post("/devices/survey-only/tap", json={"x": 2, "y": 3})
    assert response.status_code == 409
    with session_scope() as session:
        assert session.query(ScreenReservation).count() == 0


def test_reentrant_sdk_call_and_crash_cleanup(app, fleet):
    host = Host()
    with external_screen(host, "usb"):
        with external_screen(host, "usb"):
            with session_scope() as s:
                assert s.query(ScreenReservation).count() == 1
    with session_scope() as s:
        s.add(ScreenReservation(screen="A", device_id="usb", run_id="external:abandoned", acquired_at=1))
    clear_interrupted()
    with session_scope() as s:
        assert s.query(ScreenReservation).count() == 0
