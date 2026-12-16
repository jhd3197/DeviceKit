"""Exercise phone-confirmed links through the normal source, worker, and receipt interfaces."""
import base64
import hashlib
import hmac
import json
import time
import uuid
from types import SimpleNamespace

import pytest

from devicekit.db import session_scope
from devicekit.models.agent_device import AndroidShareReceipt
from devicekit.models.automation import SourcePendingItem
from test_automation_agent_screens import android, app, fleet, link, paired, Host
from test_automation_screen import create, drain_one, get, start


ROUTE = "/automations/library/import-android-shares"
SOURCES = "/automations/feed-connections"


@pytest.fixture
def outbox(app, paired, monkeypatch):
    state = SimpleNamespace(items=[], pending={}, ack=True, forged=False, salt=0)
    original = Host.run_adb_command
    def sign(purpose, nonce, digest):
        msg = f"devicekit/share/v1\n{paired.agent}\n{purpose}\n{nonce}\n{digest}"
        return hmac.new(paired.key.encode(), msg.encode(), hashlib.sha256).hexdigest()
    def shell(self, args):
        if "--method" not in args or not args[-3].startswith("share-"):
            return original(self, args)
        op, arg = args[-3][6:], args[-1]
        def reply(text):
            return "Result: Bundle[{reply=" + text + "}]"
        if op == "challenge":
            state.salt += 1
            nonce = f"{state.salt:064x}"
            state.pending[nonce] = arg
            return reply(nonce)
        nonce, digest, auth = arg.split(".")
        assert state.pending.pop(nonce) == op and auth == sign(op, nonce, digest)
        batch = json.dumps(state.items[:8], separators=(",", ":")).encode()
        actual = hashlib.sha256(batch).hexdigest()
        if op == "read":
            assert digest == "0"*64
            return reply(base64.urlsafe_b64encode(batch).decode().rstrip("=") + "." +
                         (sign("result", nonce, actual) if not state.forged else "0"*64))
        if not state.ack or actual != digest:
            return ""
        del state.items[:8]
        return reply(sign("removed", nonce, actual))
    monkeypatch.setattr(Host, "run_adb_command", shell)
    return state


def item(title):
    return {"id":str(uuid.uuid4()),"title":title,"url":"https://example.org/"+title,"added_ms":int(time.time()*1000)}


def binding(app, installation, name, kind="share"):
    source = app.post(SOURCES,json={"name":name,"kind":kind,"min_interval_minutes":1}).json
    return {"source_id":source["id"],"revision":source["revision"],"link_id":installation["id"]}


def review(app, options):
    response = app.post(ROUTE,json=options)
    assert response.status_code == 200, response.json
    assert response.headers["Cache-Control"] == "no-store"
    return {**options,"commit":True,"fingerprint":response.json["fingerprint"]}


def test_explicit_import_retries_ack_without_double_delivery(app, outbox):
    installation = link(app)
    target = binding(app, installation, "Reader links")
    other = binding(app, installation, "Work links")
    outbox.items = [item("one"),item("two"),item("one")]
    plan = review(app, target)
    with session_scope() as s:
        assert s.query(SourcePendingItem).count() == s.query(AndroidShareReceipt).count() == 0
    outbox.ack = False
    first = app.post(ROUTE,json=plan)
    assert first.status_code == 200 and first.json["staged"] == 2 and not first.json["acknowledged"]
    assert app.post(ROUTE,json=plan).status_code == 409
    outbox.ack = True
    result = app.post(ROUTE,json=review(app,other))
    assert result.json["staged"] == 0 and result.json["acknowledged"] and result.json["previously_imported"] == 3
    assert outbox.items == []
    flow = create(app, "Collect phone links", steps=[{"type":"collect_feed_items","config":{"source_id":target["source_id"]}}])
    run = start(app,flow)
    drain_one()
    assert get(app,run)["status"] == "completed"
    assert app.get(SOURCES+"/"+target["source_id"]+"/items").json["count"] == 2
    assert app.get(SOURCES+"/"+other["source_id"]+"/items").json["count"] == 0


def test_import_fences_foreign_or_changed_inputs_and_never_acknowledges_them(app, outbox, android):
    target = binding(app, link(app), "Workspace shares")
    outbox.items = [item("first")]
    plan = review(app,target)
    assert app.post(ROUTE,json=plan,headers={"Actor":"legacy"}).status_code == 403
    assert app.post(ROUTE,json=plan,headers={"Workspace":"foreign"}).status_code == 400
    outbox.items.append(item("second"))
    assert app.post(ROUTE,json=plan).status_code == 409
    outbox.forged = True
    assert app.post(ROUTE,json=target).status_code == 409
    outbox.forged = False
    android.locked = True
    assert app.post(ROUTE,json=target).status_code == 409
    android.locked = False
    review(app,target)
    assert app.put(SOURCES+"/"+target["source_id"],json={"enabled":False,"revision":target["revision"]}).status_code == 200
    assert app.post(ROUTE,json=plan).status_code == 409
    assert len(outbox.items) == 2
    with session_scope() as s:
        assert s.query(SourcePendingItem).count() == s.query(AndroidShareReceipt).count() == 0


def test_two_share_connections_preserve_one_dismissed_x_post(app, outbox):
    from devicekit.services import shared_posts
    installation = link(app)
    for i, url in enumerate(("https://x.com/reader/status/12345?from=phone",
                             "https://twitter.com/different/status/12345")):
        source = binding(app,installation,"Reading "+str(i),"share-review")
        outbox.items = [{**item("PrivateTitle"), "url":url}, item("ordinary")]
        assert app.post(ROUTE,json=review(app,source)).json["staged"] == 2
        flow = create(app,"Route shared links",steps=[{"type":"collect_feed_items","config":{"source_id":source["source_id"]}}])
        path = "/automations/"+flow+"/rehearsal"
        plan = app.post(path,json={}).json
        preview = app.post(path,json={"commit":True,"fingerprint":plan["fingerprint"]}).json["id"]
        drain_one()
        from ast import literal_eval
        expected = literal_eval(get(app,preview)["step_results"][0]["output"])
        assert expected["would_add_to_review"] == 1-i
        assert shared_posts.listing(None, "inbox", 10, 0)["count"] == 0
        live = start(app,flow)
        drain_one()
        actual = literal_eval(get(app,live)["step_results"][0]["output"])
        assert actual["added_to_review"] == 1-i and actual["already_reviewed"] == i
        articles = app.get(SOURCES+"/"+source["source_id"]+"/items").json
        assert articles["count"] == 2 and "PrivateTitle" not in str(articles) and "?from=phone" not in str(articles)
        if not i:
            shared_posts.dismiss(None, "12345")
    assert shared_posts.listing(None, "inbox", 10, 0)["count"] == 0
    assert shared_posts.listing(None, "dismissed", 10, 0)["items"][0]["topic"] == "Reading 0"
