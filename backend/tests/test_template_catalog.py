"""Exercise the dashboard contract through real routes with an isolated database."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, g, request
import pytest

from devicekit.jobs.consumer import JobConsumer
from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG, JobService
from devicekit.mixins.automation import AutomationMixin
from devicekit.mixins.jobs import JobsMixin
from devicekit.mixins.workflow import WorkflowMixin
from devicekit.queue_bus.service import QueueBusService
from devicekit.routes.automations import make_blueprint
from devicekit.services.template_catalog import catalog
from devicekit.template_api import approval
from template_host import reviewed_copy


class Host(AutomationMixin, JobsMixin, WorkflowMixin):
    def broadcast(self, *args):
        pass

    def get_extension(self, slug):
        return None

    def get_agent_capabilities(self, device):
        return {"accessibility": True}

    def exists_by_text(self, text, device_id, timeout):
        return text == "Home"


@pytest.fixture
def app(fresh_db):
    server = Flask(__name__)
    host = Host()
    host.init_jobs()
    limiter = SimpleNamespace(limit=lambda _: lambda f: f)
    server.register_blueprint(make_blueprint(host, limiter))

    @server.before_request
    def scope():
        g.principal = SimpleNamespace(workspace_id=request.headers.get("Workspace"))

    yield server.test_client()
    from devicekit.jobs import registry
    registry.clear()


def test_examples_match_bundled_copies(app):
    entries = app.get("/automations/templates").json["templates"]
    root = Path(__file__).resolve().parents[2]
    for name in ("worker-check", "tunotica-channel-dry-run", "tunotica-edition-check"):
        entry = next(e for e in entries if e["slug"] == name)
        example = root / "examples/automations" / (name + ".json")
        assert entry["automation"] == json.loads(example.read_text(encoding="utf-8"))


@pytest.mark.parametrize("slug,inputs", [
    ("worker-check", {}),
    ("capability-check", {"capability": "accessibility"}),
    ("screen-check", {"text": "Home", "delay": 1}),
])
def test_preview_install_run(app, slug, inputs):
    url = "/automations/templates/" + slug
    plan = app.post(url+"/preview", json={"inputs": inputs}).json
    assert not plan["blockers"]
    assert not plan["existing_id"]
    options = {"inputs": inputs, "fingerprint": plan["fingerprint"]}
    added = app.post(url+"/install", json=options)
    assert added.status_code == 201
    id_ = added.json["id"]
    assert app.post(url+"/install", json=options).json == {"id": id_, "created": False}
    assert app.post(url+"/preview", json={"inputs": inputs}).json["existing_id"] == id_
    assert JobService.count() == 0
    doc = reviewed_copy(id_, plan["fingerprint"])
    if slug == "screen-check":
        assert not plan["remote_eligible"]
        assert doc["graph"]["nodes"][-1]["config"]["value"] == "Home"
        with pytest.raises(ValueError):
            approval(slug, doc, "test")
    else:
        assert plan["remote_eligible"]
        assert approval(slug, doc, "test")["steps"] == doc["steps"]
    run = app.post(f"/automations/{id_}/run", json={"device_id": "test", "fingerprint": plan["fingerprint"]})
    assert run.status_code == 201
    message, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
    JobConsumer().process_message(message)
    assert app.get("/automations/runs/"+run.json["id"]).json["status"] == "completed"


def test_preserves_customizations_and_scopes_install(app):
    url = "/automations/templates/worker-check"
    fp = app.post(url+"/preview", json={}).json["fingerprint"]
    args = {"fingerprint": fp}
    first = app.post(url+"/install", json=args).json["id"]
    headers = {"Workspace": "office"}
    other = app.post(url+"/install", json=args, headers=headers).json["id"]
    assert first != other
    assert not app.post(url+"/preview", json={}, headers=headers).json["remote_eligible"]
    app.put("/automations/"+first, json={"name": "Edited"})
    with pytest.raises(ValueError, match="changed"):
        reviewed_copy(first, fp)
    assert app.post(f"/automations/{first}/run", json={**args, "device_id": "test"}).status_code == 409
    assert app.post(url+"/install", json=args).status_code == 201
    assert app.get("/automations/"+first).json["name"] == "Edited"


def test_deny_overrides_invalid_inputs_and_stale_preview(app):
    url = "/automations/templates/screen-check"
    for inputs in [[], {"text": "{{trigger.body}}"}, {"delay": True},
                   {"delay": 6000}, {"text": " "}, {"device_id": "x"}]:
        assert app.post(url+"/preview", json={"inputs": inputs}).status_code == 400
    fp = app.post(url+"/preview", json={}).json["fingerprint"]
    assert app.post(url+"/install", json={"inputs": {"text": "Other"}, "fingerprint": fp}).status_code == 409
    assert app.post(url+"/install", json={"steps": [], "fingerprint": fp}).status_code == 400
    url = "/automations/templates/tunotica-channel-dry-run"
    assert app.post(url+"/preview", json={"inputs": {"dry_run": "no"}}).status_code == 400
    plan = app.post(url+"/preview", json={}).json
    assert "devicekit-whatsapp" in plan["blockers"][0]
    assert app.post(url+"/install", json={"fingerprint": plan["fingerprint"]}).status_code == 409
    assert app.get("/automations").json["count"] == 0


@pytest.mark.parametrize("kind", ["webhook-trigger", "dk.event-trigger", "cron-trigger"])
def test_import_cannot_arm_triggers(app, kind):
    graph = copy.deepcopy(catalog()["screen-check"]["automation"]["graph"])
    graph["nodes"][0]["type"] = kind
    assert app.post("/automations/import", json={"name": "Auto", "graph": graph}).status_code == 400
    assert app.get("/automations").json["count"] == 0
