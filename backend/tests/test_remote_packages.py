"""A remote client can only invoke the complete versioned package reviewed on this host."""
import json
from pathlib import Path
import uuid

import pytest
from starlette.testclient import TestClient

import template_policy
from devicekit.db import session_scope
from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG
from devicekit.models import Automation, AutomationRun
from devicekit.queue_bus.service import QueueBusService
from devicekit.services import remote_packages
from devicekit.template_api import make_app
from test_automation_bundles import install, transfer
from test_automation_screen import drain_one
from test_template_api import headers, principal
from test_template_catalog import Host, app


EXAMPLES = Path(__file__).resolve().parents[2] / "examples/template-packages"


@pytest.fixture
def package_host(app, tmp_path):
    QueueBusService.ensure_queue(GROUP_SLUG, QUEUE_SLUG)
    workspace = str(uuid.uuid4())
    def imported(slug, **bindings):
        bundle = json.loads((EXAMPLES / (slug + "-r1.devicekit.json")).read_text())
        _, item = transfer(app, bundle, workspace)
        return install(app, item["id"], workspace, **bindings)
    child = imported("worker-check")
    parent = imported("worker-group", child_bindings={"child-1": child})
    runtime = Host()
    path = tmp_path / "policy.json"
    template_policy.save(path, {"templates": {}, "clients": {"pc": principal(names=("group",))}})
    def review(**extra):
        return remote_packages.local_review(runtime, {"workspace": workspace, "workflow": parent, **extra}, tmp_path)
    preview = review()
    assert len(preview["summary"]["packages_installed"]) == 2
    assert preview["summary"]["graphs"][0]["nodes"][0]["config"]["flowId"] == child
    review(name="group", fingerprint=preview["fingerprint"])
    with TestClient(make_app(path, runtime=runtime), base_url="https://host") as client:
        yield client, child, parent, workspace, review, imported, path


def test_remote_graph_runs_actual_child_and_only_returns_receipt(package_host):
    client, _, parent, workspace, _, _, _ = package_host
    data = headers()
    url = "/v1/templates/group/runs"
    response = client.post(url, headers=data)
    assert response.status_code == 202, response.text
    key = response.json()["run_id"]
    drain_one()
    receipt = client.get("/v1/runs/" + key, headers=data).json()
    assert receipt["status"] == "completed" and receipt["completed_steps"] == 1
    assert client.post(url, headers=data).json()["run_id"] == key
    assert not {"device_id", "graph", "trigger", "step_results"} & receipt.keys()
    with session_scope() as session:
        row = session.get(AutomationRun, key)
        assert row.automation_id == parent and row.kind == "graph" and row.owner_scope == "workspace:" + workspace
        assert {p["slug"] for p in row.trigger["template_packages"]} == {"worker-check", "worker-group"}
        assert row.step_results[0]["status"] == "completed"


@pytest.mark.parametrize("edit", ["child", "limit", "provider", "revoked"])
def test_remote_package_is_checked_again_at_dispatch(package_host, edit, monkeypatch):
    client, child, parent, _, _, _, path = package_host
    queued = client.post("/v1/templates/group/runs", headers=headers()).json()
    if edit == "provider":
        monkeypatch.setitem(Host._ext_step_types, "wait", {"execute": lambda *_: pytest.fail("Unreviewed handler")})
    elif edit == "revoked":
        policy = template_policy.read(path)
        policy["clients"] = {}
        template_policy.save(path, policy)
    else:
        with session_scope() as session:
            if edit == "child":
                session.get(Automation, child).steps = [{"type": "wait", "config": {"delay": 350}}]
            else:
                session.get(Automation, parent).execution_limits = {"seconds": 1}
    drain_one()
    with session_scope() as session:
        row = session.get(AutomationRun, queued["run_id"])
        assert row.status == "blocked" and not row.step_results
        assert row.trigger["outcome"]["code"] == "approval_changed"


def test_package_review_scopes_and_rejects_writes(package_host):
    _, _, parent, workspace, review, imported, path = package_host
    with pytest.raises(ValueError, match="workspace"):
        review(workspace=str(uuid.uuid4()), workflow=parent)
    save = imported("reader-save", inputs={"1.item_id": "field-notes"}, device="one")
    with pytest.raises(ValueError, match="remote package review"):
        review(workflow=save)
    with pytest.raises(ValueError, match="changed"):
        review(name="other", fingerprint="0"*64)
    assert set(template_policy.read(path)["templates"]) == {"group"}
