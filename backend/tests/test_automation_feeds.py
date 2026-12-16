"""Local credentials and feed collection through the normal template, worker and result paths."""
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from flask import g, request
import pytest

from devicekit.db import session_scope
from devicekit.jobs.models import Job
from devicekit.mixins.vault import VaultMixin
from devicekit.models.automation import FeedConnection
from devicekit.services import feed_documents, feed_transport
from test_automation_bundles import install, transfer
from test_automation_library import app, call
from test_automation_screen import drain_one
from test_workflow_feed_transport import trusted_server

ROOT = "/automations/feed-connections"
URL = "https://feed.example.org/articles"
KEY = "only-for-this-feed"
HOME = {"Workspace": "home", "Human-Admin": "yes"}


@pytest.fixture
def api(app):
    @app.application.before_request
    def principal_kind():
        g.principal.kind = "user" if request.headers.get("Human-Admin") else "apikey"
        g.principal.is_admin = True
    return app


def document(now):
    stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
    items = [{"id": "1", "title": "First entry", "url": "/article/1", "date_published": stamp},
             {"id": "1", "title": "Duplicate", "date_published": stamp},
             {"id": "old", "title": "Old entry", "date_published": "2020-01-01T00:00:00Z"},
             {"id": "private", "title": "Echo " + KEY, "date_published": stamp}]
    return json.dumps({"version":"https://jsonfeed.org/version/1.1", "items":items}).encode()


def test_bind_vault_install_preview_collect_and_repeat(api, monkeypatch):
    vaults = VaultMixin()
    vault = vaults.create_vault("Feed service", workspace_id="home")
    vaults.set_secret(vault["id"], "FEED_TOKEN", KEY)
    credential, = api.get(ROOT, headers=HOME).json["credentials"]
    data = {"name":"Local edition", "url":URL, "kind":"json", "secret_id":credential["id"],
            "min_interval_minutes":5, "max_age_hours":24}
    assert api.post(ROOT, json=data, headers={"Workspace":"home"}).status_code == 403
    foreign = {"Workspace":"other", "Human-Admin":"yes"}
    assert api.post(ROOT, json=data, headers=foreign).status_code == 400
    response = api.post(ROOT, json=data, headers=HOME)
    assert response.status_code == 201, response.json
    source = response.json["id"]
    assert "credentials" not in api.get(ROOT, headers={"Workspace":"home"}).json
    assert api.get(ROOT, headers=foreign).json["sources"] == []
    assert KEY not in api.get(ROOT, headers=HOME).text

    path = Path(__file__).resolve().parents[2] / "examples/template-packages/feed-inbox-r1.devicekit.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    _, imported = transfer(api, bundle, "home")
    flow = install(api, imported["id"], "home", inputs={"1.source_id":source})
    _, foreign_item = transfer(api, bundle, "other")
    call(api, "install", {"item":foreign_item["id"], "inputs":{"1.source_id":source}}, 400, headers=foreign)
    preview = call(api, "save", {"copy":flow, "name":"Collect feed items"}, headers=HOME)
    assert preview["after"] == bundle["recipe"]
    assert source not in json.dumps(preview["after"]) and KEY not in json.dumps(preview)
    fetches = []
    def read(url, secret):
        assert url == URL and secret == KEY
        fetches.append(url)
        return document(time.time())
    monkeypatch.setattr(feed_transport, "fetch", read)
    url = "/automations/" + flow
    rehearsal = api.post(url+"/rehearsal", json={}, headers=HOME).json
    assert not rehearsal["blockers"]
    run = api.post(url+"/rehearsal", json={"commit":True, "fingerprint":rehearsal["fingerprint"]}, headers=HOME).json
    drain_one()
    history = lambda rid: api.get("/automations/runs/"+rid, headers=HOME).json
    assert "would_collect" in history(run["id"])["step_results"][0]["output"]
    assert api.get(f"{ROOT}/{source}/items", headers=HOME).json["count"] == 0
    for expected in ("skipped", "completed", "completed"):
        if expected == "completed":
            with session_scope() as s:
                s.get(FeedConnection, source).last_attempt_at -= 600
        run = api.post(url+"/run", json={}, headers=HOME).json
        drain_one()
        record = history(run["id"])
        assert record["status"] == expected, record
        assert not record["device_id"] and KEY not in json.dumps(record)
    assert len(fetches) == 3
    item, = api.get(f"{ROOT}/{source}/items", headers=HOME).json["items"]
    assert item["title"] == "First entry" and item["url"] == "https://feed.example.org/article/1"
    assert api.get(f"{ROOT}/{source}/items", headers=foreign).status_code == 400
    with session_scope() as s:
        assert all(KEY not in row.payload and URL not in row.payload for row in s.query(Job) if row.payload)
    queued = api.post(url+"/run", json={}, headers=HOME).json
    assert api.put(f"{ROOT}/{source}", json={"enabled":False,"revision":1}, headers=HOME).status_code == 200
    assert api.put(f"{ROOT}/{source}", json={"enabled":True,"revision":1}, headers=HOME).status_code == 409
    drain_one()
    assert history(queued["id"])["trigger"]["outcome"]["code"] == "feed_changed"
    assert len(fetches) == 3
    api.put(f"{ROOT}/{source}", json={"enabled":True,"revision":2}, headers=HOME)
    assert api.post(url+"/run", json={}, headers=HOME).status_code == 409
    assert install(api, imported["id"], "home", copy=flow, inputs={"1.source_id":source}) == flow


def test_read_rss_and_atom():
    rss = b'<rss version="2.0"><channel><item><guid>1</guid><title><![CDATA[Owned journal]]></title><link>/one</link></item></channel></rss>'
    atom = b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>1</id><title>Owned journal</title><link href="/one"/></entry></feed>'
    for raw in (rss, atom):
        rows, detail = feed_documents.read(raw, "rss", URL, now=time.time(), max_age_hours=None)
        assert len(rows) == 1 and rows[0]["title"] == "Owned journal"
        assert rows[0]["url"] == "https://feed.example.org/one" and not detail["truncated"]
    with pytest.raises(ValueError, match="declarations"):
        feed_documents.read(b'<!DOCTYPE rss><rss/>', "rss", URL, now=0, max_age_hours=None)
    with pytest.raises(ValueError, match="512"):
        feed_documents.read(b"x" * (feed_documents.MAX_BYTES + 1), "rss", URL, now=0, max_age_hours=None)


def test_queue_collects_over_verified_tls_with_bound_vault_entry(api, trusted_server):
    name, calls = trusted_server
    vaults = VaultMixin()
    vault = vaults.create_vault("Endpoint", workspace_id="home")
    secret = vaults.set_secret(vault["id"], "FEED_TOKEN", KEY)
    created = api.post(ROOT, headers=HOME, json={"name":"TLS journal", "kind":"json",
                       "url":"https://" + name + "/journal", "secret_id":secret["id"]})
    assert created.status_code == 201, created.json
    source = created.json["id"]
    doc = api.post("/automations", headers=HOME, json={"name":"Read journal", "steps":[
        {"type":"collect_feed_items", "config":{"source_id":source}}]}).json
    assert api.post("/automations/"+doc["id"]+"/run", json={}).status_code == 404
    run = api.post("/automations/"+doc["id"]+"/run", headers=HOME, json={}).json
    drain_one()
    assert api.get("/automations/runs/"+run["id"], headers=HOME).json["status"] == "completed"
    item, = api.get(f"{ROOT}/{source}/items", headers=HOME).json["items"]
    assert item["title"] == "TLS entry" and calls == [("/journal", name, "Bearer " + KEY)]


def test_revoke_during_poll_and_expired_credential(api, monkeypatch):
    from devicekit.models.secret_vault import Secret
    vaults = VaultMixin()
    credential = vaults.set_secret(vaults.create_vault("Short", workspace_id="home")["id"], "FEED_TOKEN", KEY)
    source = api.post(ROOT, json={"name":"Review", "kind":"json", "url":URL,
                      "secret_id":credential["id"]}, headers=HOME).json["id"]
    doc = api.post("/automations", headers=HOME, json={"name":"Poll", "steps":[
        {"type":"collect_feed_items", "config":{"source_id":source}}]}).json
    def expire(*_):
        with session_scope() as s:
            s.get(Secret, credential["id"]).expires_at = time.time() - 1
        return document(time.time())
    monkeypatch.setattr(feed_transport, "fetch", expire)
    queued = api.post("/automations/"+doc["id"]+"/run", headers=HOME, json={}).json
    drain_one()
    record = api.get("/automations/runs/"+queued["id"], headers=HOME).json
    assert record["status"] == "blocked" and record["trigger"]["outcome"]["code"] == "feed_unavailable"
    assert api.get(f"{ROOT}/{source}/items", headers=HOME).json["count"] == 0
    assert KEY not in json.dumps(record)


def test_two_workers_poll_one_source_and_editors_show_only_local_choices(api, monkeypatch):
    source = api.post(ROOT, headers=HOME, json={"name": "Home journal", "kind": "json", "url": URL}).json["id"]
    other = {"Workspace": "other", "Human-Admin": "yes"}
    foreign = api.post(ROOT, headers=other, json={"name": "Other journal", "kind": "json", "url": URL}).json["id"]
    for endpoint in ("/automations/step-types", "/automations/node-pack"):
        response = api.get(endpoint, headers=HOME)
        assert response.status_code == 200
        assert "Home journal" in response.text and source in response.text and foreign not in response.text
    flow = api.post("/automations", headers=HOME, json={"name": "Collect", "steps": [
        {"type": "collect_feed_items", "config": {"source_id": source}}]}).json["id"]
    started, finish = Event(), Event()
    def held(*_):
        started.set()
        assert finish.wait(10)
        return document(time.time())
    monkeypatch.setattr(feed_transport, "fetch", held)
    queue = lambda: api.post(f"/automations/{flow}/run", headers=HOME, json={}).json["id"]
    first = queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(drain_one)
        try:
            assert started.wait(10)
            second = queue()
            drain_one()
            record = api.get("/automations/runs/" + second, headers=HOME).json
            assert record["status"] == "skipped" and record["trigger"]["outcome"]["code"] == "feed_busy"
        finally:
            finish.set()
        worker.result(10)
    assert api.get("/automations/runs/" + first, headers=HOME).json["status"] == "completed"


def test_digest_package_branches_and_freezes_items_for_review(api, trusted_server, monkeypatch):
    name, _ = trusted_server
    source = api.post(ROOT, headers=HOME, json={"name": "Edition", "kind": "json",
                      "url": "https://" + name + "/journal"}).json["id"]
    package = Path(__file__).resolve().parents[2] / "examples/template-packages/feed-digest-r1.devicekit.json"
    bundle = json.loads(package.read_text(encoding="utf-8"))
    _, item = transfer(api, bundle, "home")
    flow = install(api, item["id"], "home", inputs={"2.source_id": source})
    assert call(api, "save", {"copy": flow, "name": bundle["recipe"]["name"]}, headers=HOME)["after"] == bundle["recipe"]

    run_url = "/automations/" + flow
    digest_url = f"{ROOT}/{source}/digests"
    def run(*, rehearse=False):
        if rehearse:
            plan = api.post(run_url + "/rehearsal", headers=HOME, json={}).json
            assert not plan["blockers"], plan
            queued = api.post(run_url + "/rehearsal", headers=HOME,
                              json={"commit": True, "fingerprint": plan["fingerprint"]})
        else:
            queued = api.post(run_url + "/run", headers=HOME, json={})
        assert queued.status_code == 201, queued.json
        drain_one()
        history = api.get("/automations/runs/" + queued.json["id"], headers=HOME).json
        assert history["status"] == "completed", history
        assert "TLS entry" not in json.dumps(history)
        with session_scope() as s:
            s.get(FeedConnection, source).last_attempt_at -= 3600
        return {step["node_id"]: step for step in history["step_results"]}

    run(rehearse=True)
    assert api.get(digest_url, headers=HOME).json == []
    snapshot = json.loads(run()["s4"]["output"])
    assert snapshot["count"] == 1
    first = digest_url + "/" + snapshot["digest_id"]
    assert [r["title"] for r in api.get(first, headers=HOME).json["items"]] == ["TLS entry"]
    assert api.get(first, headers={"Workspace": "other"}).status_code == 404
    assert run()["s4"]["status"] == "skipped"
    assert len(api.get(digest_url, headers=HOME).json) == 1
    more = {"version": "https://jsonfeed.org/version/1.1", "items": [{"id": "new", "title": "Second"}]}
    monkeypatch.setattr(feed_transport, "fetch", lambda *_: json.dumps(more).encode())
    later = json.loads(run()["s4"]["output"])
    assert later["count"] == 2 and later["digest_id"] != snapshot["digest_id"]
    assert len(api.get(first, headers=HOME).json["items"]) == 1
    assert [r["title"] for r in api.get(digest_url + "/" + later["digest_id"], headers=HOME).json["items"]] == ["Second", "TLS entry"]


def test_item_cursor_stays_stable_when_new_items_arrive(api):
    from devicekit.models.automation import FeedArticle
    source = api.post(ROOT, headers=HOME, json={"name": "Inbox", "kind": "rss", "url": URL}).json["id"]
    url = f"{ROOT}/{source}/items?limit=2"
    def save(key, received, published):
        with session_scope() as s:
            s.add(FeedArticle(source_id=source, item_key=key*64, title=key, received_at=received, published_at=published))
    for key, received, published in (("a", 2, 1), ("b", 2, 1), ("c", 2, None), ("d", 1, 2)):
        save(key, received, published)
    first = api.get(url, headers=HOME).json
    assert [item["title"] for item in first["items"]] == ["a", "b"]
    save("e", 3, 3)
    page = api.get(url+"&cursor="+first["next_cursor"], headers=HOME).json
    assert [item["title"] for item in page["items"]] == ["c", "d"] and page["next_cursor"] is None
    assert api.get(url+"&offset=1&cursor="+first["next_cursor"], headers=HOME).status_code == 400
    assert api.get(url+"&cursor="+"f"*64, headers=HOME).status_code == 400
