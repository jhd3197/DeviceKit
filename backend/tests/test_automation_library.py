"""End-to-end with two fake Android hierarchies. No external account or device."""
import json
import pytest
from test_template_catalog import app, Host
from devicekit.jobs.consumer import JobConsumer
from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG
from devicekit.queue_bus.service import QueueBusService
from devicekit.services import activation
from devicekit.services.screen_actions import READER
from template_host import reviewed_copy


def call(app, op, body, status=200, **opts):
    r = app.post("/automations/library/"+op, json=body, **opts)
    assert r.status_code == status, r.json
    return r.json


def apply(app, op, **body):
    plan = call(app, op, body)
    return call(app, op, dict(body, fingerprint=plan["fingerprint"], commit=True))


class Phone:
    def __init__(self, serial):
        self.resource = "saved" if serial == "one" else "saved_marker"

    def app_current(self):
        return {"package": READER}

    def dump_hierarchy(self):
        return (f'<hierarchy><node package="{READER}" text="PRIVATE" '
                f'resource-id="{READER}:id/{self.resource}"/></hierarchy>')


def queue(app, id_):
    r = app.post(f"/automations/{id_}/run", json={})
    assert r.status_code == 201, r.json
    return r.json["id"]


def drain(app, run):
    message, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
    JobConsumer().process_message(message)
    return app.get("/automations/runs/"+run).json["status"]


def test_two_layouts_and_pinned_queue(app, monkeypatch):
    monkeypatch.setattr(Host, "get_device", lambda _, id_: Phone(id_), raising=False)
    first = apply(app, "record", name="Saved item", device="one", resource=READER+":id/saved")
    second = apply(app, "install", item=first["template"], device="two")
    assert apply(app, "install", item=first["template"], device="two") == second
    one, two = first["automation_id"], second["automation_id"]
    assert "PRIVATE" not in json.dumps(app.get("/automations/library").json)
    assert drain(app, queue(app, one)) == "completed"
    pending = queue(app, two)
    args = dict(device="two", item=first["id"], resource=READER+":id/saved_marker")
    plan = call(app, "record", args)
    assert len(plan["affected"]) == 2
    assert plan["results"] == ["Verified", "Verified"]
    apply(app, "record", **args)
    assert drain(app, pending) == "failed"
    result = app.get("/automations/runs/"+pending).json["step_results"][0]
    assert result["check_id"] == first["id"] and result["revision"] == 1
    assert "failure_screenshot" not in result and "debug_bundle_id" not in result
    assert app.post(f"/automations/{two}/run", headers={"Workspace":"other"}, json={}).status_code == 404
    for copy in (one, two):
        assert drain(app, queue(app, copy)) == "completed"
    assert call(app, "replay", {"sample": "ambiguous", "copy": one})["results"][0]["result"] == "Ambiguous match"
    assert call(app, "replay", {"sample": "login", "copy": one})["results"][0]["result"] == "Missing element"
    call(app, "replay", {"copy": two}, 404, headers={"Workspace": "other"})
    apply(app, "select", item=first["id"], version=1)
    assert drain(app, queue(app, two)) == "failed"
    report = app.get("/automations/action-health").json
    assert report["observations"] == 5
    failed = report["groups"][0]
    assert (failed["device"], failed["check_id"], failed["revision"]) == ("two", first["id"], 1)
    assert failed["counts"] == {"failed": 2} and failed["reasons"] == {"Missing element": 2}
    assert app.get("/automations/runs/"+failed["last_failure_run_id"]).json["status"] == "failed"
    assert app.get("/automations/action-health", headers={"Workspace": "other"}).json["observations"] == 0
    assert app.get("/automations/action-health?mode=rehearsal").json["observations"] == 0
    assert app.get("/automations/action-health?mode=any").status_code == 400
    assert "PRIVATE" not in json.dumps(report)
    assert app.post(f"/automations/{one}/run", json={"device_id": "two"}).status_code >= 400
    with pytest.raises(ValueError, match="local only"):
        reviewed_copy(one, None)


def test_manual_graph_recipe_runs_bound_shared_check(app, monkeypatch):
    monkeypatch.setattr(Host, "get_device", lambda _, id_: Phone(id_), raising=False)
    first = apply(app, "record", name="Reader", device="one", resource=READER+":id/saved")
    h = Host()
    id_ = first["automation_id"]
    graph = h.get_automation_graph(id_)
    h.save_automation_graph(id_, graph['graph'])
    recipe = apply(app, "save", copy=id_, name="Reader graph")
    target = apply(app, "install", item=recipe['id'], device="one")["automation_id"]
    assert drain(app, queue(app, target)) == "completed"


def test_samples_never_use_executor_and_repair_rejects_overlap(app):
    result = apply(app, "record", sample="original", resource=READER+":id/saved", name="Reader")
    call(app, "record", dict(item=result["id"], sample="updated", resource=READER+":id/toolbar"), 400)
    call(app, "record", dict(sample="ambiguous", resource=READER+":id/saved", name="Bad"), 400)
    assert call(app, "replay", {"copy": result["automation_id"]})["results"][0]["result"] == "Verified"
    call(app, "select", dict(item=result["id"], version=1, commit=True), 409)


def test_channel_recipe_updates_one_copy_without_leaking_bindings(app, monkeypatch):
    host = Host()
    kind = "whatsapp_post_channel"
    fields = ("channel", "dry_run", "post_key")
    monkeypatch.setitem(Host._ext_step_types, kind, {"config": {k: {"type": "text"} for k in fields}})
    monkeypatch.setattr(Host, "get_extension_config_raw", lambda *_: {"feed_url": "PRIVATE"}, raising=False)
    cfg = dict(post_key="piezas", dry_run="yes", channel="PRIVATE")
    a = host.create_automation("PRIVATE", steps=[{"label": "PRIVATE", "type": kind, "config": cfg}])
    host.ensure_webhook_token(a["id"])
    recipe = apply(app, "save", copy=a["id"], name="Edition")["id"]
    copies = []
    for phone in ("one", "two"):
        args = dict(item=recipe, inputs={"1.channel": "PRIVATE"+phone}, device=phone)
        id_ = apply(app, "install", **args)["automation_id"]
        copies.append((id_, args))
        host.create_schedule(id_, phone, 60)
    apply(app, "save", copy=a["id"], item=recipe, name="Edition updated")
    data = app.get("/automations/library").json["items"]
    assert "PRIVATE" not in json.dumps(data)
    for n, (id_, args) in enumerate(copies):
        if n == 0:
            apply(app, "install", **args, copy=id_, version=2)
        plan = activation.review(id_, None)
        assert plan["active"]["name"] == "Edition" and len(plan["intervals"]) == 1
        assert plan["draft"]["name"] == ("Edition" if n else "Edition updated")
    host.update_automation(id_, {"name": "My edit"})
    call(app, "install", dict(args, copy=id_, version=2), 409)
    call(app, "replay", {"copy": id_}, 400)


def test_migrates_selected_db_only(db_url, monkeypatch, tmp_path):
    from alembic import command
    from sqlalchemy import text
    from devicekit import db
    from devicekit.migrate import _alembic_config, check_and_prepare
    ignored = tmp_path / 'unrelated.db'
    monkeypatch.setattr(db, 'get_database_url', lambda: 'sqlite:///' + ignored.as_posix())
    db.reset()
    engine = db.init_engine(db_url)
    try:
        check_and_prepare()
        h = Host()
        id_ = h.create_automation("Existing")["id"]
        token = h.ensure_webhook_token(id_)
        h.create_schedule(id_, "one", 60)
        command.downgrade(_alembic_config(), "c2d3e4f50006")
        check_and_prepare()
        with engine.connect() as c:
            from alembic.script import ScriptDirectory
            head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
            assert c.execute(text("select version_num from alembic_version")).scalar_one() == head
        state = activation.review(id_, None)
        assert state["active"]["name"] == "Existing" and state["intervals"][0]["enabled"]
        assert state["hook_owner"] == "manual" and h.get_webhook_token(id_) == token
        assert not ignored.exists()
    finally:
        db.reset()


def test_publication_declines_stale_draft_and_keeps_independent_hook(app):
    h = Host()
    id_ = h.create_automation("First")["id"]
    token = h.ensure_webhook_token(id_)
    url = f"/automations/{id_}/activation"
    reviewed = app.get(url).json
    h.update_automation(id_, {"name": "Second"})
    assert app.post(url, json=dict(action="publish", fingerprint=reviewed["fingerprint"])).status_code == 409
    for action in ("publish", "retire"):
        res = app.post(url, json=dict(action=action, fingerprint=app.get(url).json["fingerprint"]))
        assert res.status_code == 200
        assert h.get_webhook_token(id_) == (token if action == "publish" else None)
