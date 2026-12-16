"""Link an enrolled installation to one Android profile, then run a workflow with ADB offline."""
import hashlib
import hmac
import json
import time
import uuid
from types import SimpleNamespace

from flask import g, request
import pytest

from devicekit.db import session_scope
from devicekit.models.agent_device import AgentDevice, AgentScreenLink
from devicekit.services import agent_screens
from devicekit.services.principal import Principal
from test_automation_readiness import android
from test_automation_screen import app, create, drain_one, fleet, get, start
from test_template_catalog import Host


ROUTE = "/automations/library/agent-screen"


@pytest.fixture
def paired(app, android, monkeypatch):
    state = SimpleNamespace(agent="agent-" + str(uuid.uuid4()), key="test-enrollment", replay=None, answers=[])
    with session_scope() as session:
        session.add(AgentDevice(device_id=state.agent, registered_at=time.time(), secret=state.key,
                                last_heartbeat=time.time(), online=True))
    original = Host.run_adb_command
    def shell(self, args):
        if args[-1] == agent_screens.PACKAGE:
            return f"package:{agent_screens.PACKAGE} versionCode:7"
        if "attest" in args:
            if state.replay:
                return state.replay
            message = "devicekit/screen-link/v1\n" + state.agent + "\n" + args[-1]
            mac = hmac.new(state.key.encode(), message.encode(), hashlib.sha256).hexdigest()
            response = "Result: Bundle[{proof=" + state.agent + "." + mac + "}]"
            state.answers.append(response)
            return response
        return original(self, args)
    monkeypatch.setattr(Host, "run_adb_command", shell)
    @app.application.before_request
    def actor():
        g.principal = Principal(kind=request.headers.get("Actor", "solo"), full_access=True,
                                workspace_id=request.headers.get("Workspace"))
    return state


def inspect(app, headers=None):
    return app.post(ROUTE, json={"mode":"inspect", "device":"usb"}, headers=headers)


def link(app):
    plan = inspect(app)
    assert plan.status_code == 200, plan.json
    result = app.post(ROUTE, json={"mode":"link","device":"usb","fingerprint":plan.json["fingerprint"]})
    assert result.status_code == 200, result.json
    return result.json


def test_linked_workflow_after_usb_disconnect_and_key_change(app, paired, fleet):
    entry = link(app)
    flow = create(app, "Agent check", steps=[{"type":agent_screens.ACTION,"config":{"link_id":entry["id"]}}])
    assert app.get("/automations/library").json["agent_screens"] == [entry]
    assert app.get("/automations/library",headers={"Workspace":"b"}).json["agent_screens"] == []
    assert app.get("/automations/"+flow,headers={"Workspace":"b"}).status_code == 404
    fleet.clear()
    run = start(app, flow)
    drain_one()
    result = get(app, run)
    assert result["status"] == "completed", result
    receipt = result["step_results"][0]["result"]
    assert receipt["online"] and receipt["agent_version_at_link"] == 7 and receipt["android_user_at_link"] == 0
    assert not result["trigger"].get("screen") and "test-enrollment" not in json.dumps(result)
    with session_scope() as session:
        session.get(AgentDevice,paired.agent).last_heartbeat = time.time()-100
    stale = start(app, flow)
    drain_one()
    assert get(app,stale)["trigger"]["outcome"]["code"] == "agent_offline"
    pending = start(app, flow)
    with session_scope() as session:
        session.get(AgentDevice,paired.agent).secret = "a different enrollment key"
    drain_one()
    assert get(app,pending)["trigger"]["outcome"]["code"] == "agent_link_changed"
    assert app.get("/automations/"+flow+"/activation").json["blocker"]
    assert app.post("/automations/"+flow+"/run",json={}).status_code == 409


def test_review_rechecks_challenge_transport_and_profile(app, paired, android):
    assert inspect(app,{"Actor":"legacy"}).status_code == 403
    assert inspect(app,{"Workspace":"b"}).status_code == 400
    preview = inspect(app).json
    paired.replay = paired.answers[-1]
    args = {"mode":"link", "device":"usb", "fingerprint":preview["fingerprint"]}
    assert app.post(ROUTE,json=args).status_code == 400
    paired.replay = None
    android.serial += 1
    assert app.post(ROUTE,json=args).status_code == 409
    entry = link(app)
    assert entry["user_serial"] == android.serial
    old = entry["id"]
    assert link(app)["id"] == old
    assert app.post(ROUTE,json={"mode":"unlink","id":old},headers={"Workspace":"b"}).status_code == 409
    assert app.post(ROUTE,json={"mode":"unlink","id":old}).status_code == 200
    assert link(app)["id"] != old
    with session_scope() as session:
        assert session.query(AgentScreenLink).count() == 1


def test_second_installation_cannot_take_over_existing_screen(app, paired):
    entry = link(app)
    paired.agent = "agent-" + str(uuid.uuid4())
    with session_scope() as session:
        session.add(AgentDevice(device_id=paired.agent, registered_at=time.time(), secret=paired.key))
    preview = inspect(app).json
    result = app.post(ROUTE,json={"mode":"link","device":"usb","fingerprint":preview["fingerprint"]})
    assert result.status_code == 409
    assert app.get("/automations/library").json["agent_screens"] == [entry]
