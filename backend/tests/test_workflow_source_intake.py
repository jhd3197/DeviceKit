"""Files, shares and expiring webhook deliveries feed one pinned workspace collector."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import time

import pytest

from devicekit.db import session_scope
from devicekit.models.automation import FeedConnection, SourceIntake
from test_automation_feeds import api, app, HOME, ROOT
from test_automation_screen import drain_one


def source(api, kind, **settings):
    res = api.post(ROOT, headers=HOME, json={"name": kind.title(), "kind": kind, "min_interval_minutes": 1, **settings})
    assert res.status_code == 201, res.json
    return res.json


def deliver(api, row, fmt, item, headers=HOME):
    return api.post(f"{ROOT}/{row['id']}/deliver?format={fmt}", data=json.dumps(item) if fmt != "rss" else item,
                    headers={**headers, "X-Source-Revision": str(row["revision"])}, content_type="application/json")


def workflow(api, row, kind="collect_feed_items"):
    return api.post("/automations", headers=HOME, json={"name": kind,
        "steps": [{"id": "source", "type": kind, "config": {"source_id": row["id"]}}]}).json["id"]


def run(api, flow, rehearsal=False):
    path = f"/automations/{flow}/" + ("rehearsal" if rehearsal else "run")
    args = {}
    if rehearsal:
        plan = api.post(path, json={}, headers=HOME).json
        args = {"commit": True, "fingerprint": plan["fingerprint"]}
    queued = api.post(path, json=args, headers=HOME)
    assert queued.status_code in (201, 202), queued.json
    drain_one()
    return api.get("/automations/runs/" + queued.json["id"], headers=HOME).json


def test_selected_file_preview_collect_digest_and_share_scope(api):
    local = source(api, "file")
    flow = workflow(api, local)
    doc = {"version": "https://jsonfeed.org/version/1.1", "items":[{"id":"entry1", "title":"First item",
                         "url":"https://example.org/1"}]}
    assert deliver(api, local, "json", doc).json["staged"] == 1
    assert deliver(api, local, "json", doc).json["already_seen"] == 1
    assert 'would_collect' in run(api, flow, True)["step_results"][0]["output"]
    path = f"{ROOT}/{local['id']}"
    assert api.get(path + "/intake", headers=HOME).json["pending"] == 1
    assert api.get(path + "/items", headers=HOME).json["count"] == 0
    assert run(api, flow)["status"] == "completed"
    assert api.get(path + "/intake", headers=HOME).json["pending"] == 0
    assert api.get(path + "/items", headers=HOME).json["items"][0]["title"] == "First item"
    assert deliver(api, local, "json", doc).json["already_seen"] == 1
    assert run(api, flow)["status"] == "skipped"
    assert run(api, workflow(api, local, "prepare_feed_digest"))["status"] == "completed"
    digest, = api.get(path + "/digests", headers=HOME).json
    assert api.get(path + "/digests/" + digest["id"], headers=HOME).json["items"][0]["url"] == "https://example.org/1"
    shared = source(api, "share")
    item = {"id":"selected-link", "title":"Reading", "url":"https://example.org/read"}
    assert deliver(api, shared, "item", item, {"Workspace":"foreign"}).status_code == 400
    assert deliver(api, shared, "item", item).json["staged"] == 1
    assert deliver(api, shared, "item", {**item, "url":"file:///private"}).status_code == 400
    assert deliver(api, shared, "item", {**item, "path":"C:/private"}).status_code == 400
    assert run(api, workflow(api, shared))["status"] == "completed"


def test_webhook_scope_receipt_replay_disabled_and_expired(api):
    row = source(api, "webhook", max_age_hours=1)
    key_url = f"{ROOT}/{row['id']}/delivery-key"
    data = {"generation":0, "hours":2}
    assert api.post(key_url, headers={"Workspace":"home"}, json=data).status_code == 403
    grant = api.post(key_url, headers=HOME, json=data)
    assert grant.status_code == 200 and grant.headers["Cache-Control"] == "no-store"
    token, path = grant.json["token"], grant.json["path"]
    assert token not in path and token not in str(api.get(ROOT, headers=HOME).json)
    headers = {"Authorization":"Bearer "+token}
    item = {"id":"receipt-1","title":"Read the new edition","published_at":datetime.now(timezone.utc).isoformat()}
    assert api.post(path, headers={}, json=item).status_code == 401
    assert api.post(path, headers=headers, json={"id":"1","title":"No date"}).status_code == 400
    assert api.post(path, headers=headers, json={**item, "published_at":"2000-01-01T00:00:00Z"}).json["skipped"]["stale"] == 1
    def send(_):
        with api.application.test_client() as client:
            return client.post(path, headers=headers, json=item).json["staged"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sorted(pool.map(send, range(3))) == [0,0,1]
    with session_scope() as session:
        intake = session.get(SourceIntake, row["id"])
        assert intake.key_hash != token
        intake.key_expires_at = time.time() - 1
    assert api.post(path, headers=headers, json=item).status_code == 401
    assert api.post(key_url, headers=HOME, json=data).status_code == 409
    next_key = api.post(key_url, headers=HOME, json={"generation":1,"hours":1}).json["token"]
    assert api.put(f"{ROOT}/{row['id']}", json={"enabled":False,"revision":1}, headers=HOME).status_code == 200
    assert api.put(f"{ROOT}/{row['id']}", json={"enabled":True,"revision":2}, headers=HOME).status_code == 200
    assert api.post(path, headers={"Authorization":"Bearer "+next_key}, json=item).status_code == 401


def test_upload_caps_and_freshness_at_collection(api, monkeypatch):
    from devicekit.services import source_intake
    row = source(api, "share", max_age_hours=1)
    monkeypatch.setattr(source_intake, "MAX_PENDING", 1)
    monkeypatch.setattr(source_intake, "MAX_DELIVERIES", 2)
    assert deliver(api, row, "item", {"id":"1", "title":"First"}).status_code == 202
    assert deliver(api, row, "item", {"id":"2", "title":"Excess"}).status_code == 429
    assert deliver(api, row, "item", {"id":"1", "title":"First"}).status_code == 202
    assert deliver(api, row, "item", {"id":"1", "title":"First"}).status_code == 429
    with session_scope() as session:
        from devicekit.models.automation import SourcePendingItem
        session.query(SourcePendingItem).filter_by(source_id=row["id"]).one().published_at -= 7200
    assert run(api, workflow(api, row))["status"] == "completed"
    assert api.get(f"{ROOT}/{row['id']}/items", headers=HOME).json["count"] == 0
    data = b' ' * (512*1024+1)
    response = api.post(f"{ROOT}/{row['id']}/deliver?format=item", data=data, headers={**HOME, "X-Source-Revision":"1"})
    assert response.status_code == 413
