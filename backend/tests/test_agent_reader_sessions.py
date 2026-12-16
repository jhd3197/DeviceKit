"""Fresh item-state proofs stay scoped to one approved installation and request."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import json
from pathlib import Path
import time
import socket
import ssl
from types import SimpleNamespace
import uuid
import pytest

from devicekit.services import reader_sessions as rs
from devicekit.services.run_outcomes import BlockRun, CancelRun
from devicekit.db import session_scope
from devicekit.models.automation import AppAccount
from devicekit.services import agent_screens, app_accounts
from test_automation_agent_screens import app, android, fleet, paired, link
from test_automation_library import apply
from test_automation_screen import get, start, drain_one
from test_template_catalog import Host


@pytest.fixture
def live(monkeypatch):
    link = SimpleNamespace(generation="test-link", key_epoch="old", agent_id="agent", user_serial=14)
    session = rs.ReaderSession(link, "local-test-key", "global", 5, 120)
    monkeypatch.setattr(session, "current", lambda: True)
    return session


def report(session, sequence, reply="-", status="ready", version=0, serial=-1):
    return {"session":session.id, "sequence":sequence, "reply":reply, "status":status, "version":version,
            "user_serial":serial, "proof":rs.signature(session.key, session.id, sequence,reply,status,version,serial)}


def first_question(session):
    deadline = time.monotonic()+3
    while time.monotonic() < deadline:
        answer = session.poll(report(session,session.sequence+1))
        if "request" in answer:
            return answer["request"]
        time.sleep(.01)
    raise AssertionError("The Reader check never reached the phone")


@pytest.mark.parametrize("status,version,serial,expected", [
    ("yes",5,14,None), ("no",5,14,"reader_item_unread"), ("locked",0,-1,"phone_locked"),
    ("profile_changed",0,-1,"app_account_changed"), ("yes",4,14,"reader_unavailable"),
    ("yes",5,2,"app_account_changed"), ("unsupported",0,-1,"reader_unavailable")])
def test_each_run_requires_fresh_matching_report(live,status,version,serial,expected):
    live.poll(report(live,1))
    with ThreadPoolExecutor(1) as pool:
        work = pool.submit(live.inspect,"global",live.link,"field-notes","read")
        question = first_question(live)
        assert set(question) == {"item","id","field"} and question["field"] == "read"
        live.poll(report(live,live.sequence+1,question["id"],status,version,serial))
        if expected:
            with pytest.raises(BlockRun) as rejected:
                work.result(timeout=2)
            assert rejected.value.code == expected
        else:
            assert work.result(timeout=2) == {"item_id":"field-notes","state":"read","confirmed":True,
                                               "app_version_code":5,"user_serial":14}
        assert not live.requests
        second = pool.submit(live.inspect,"global",live.link,"field-notes","read")
        newer = first_question(live)
        assert newer["id"] != question["id"]
        assert "request" in live.poll(report(live,live.sequence+1,question["id"],"yes",5,14))
        assert not second.done()
        assert live.poll(report(live,live.sequence+1,status="stopped")) == {"closed":True}
        with pytest.raises(BlockRun):
            second.result(timeout=2)


def test_scope_freshness_replay_and_tampered_proof(live,monkeypatch):
    signed = report(live,1)
    for invalid in ({**signed,"sequence":True}, {**signed,"session":"other"}, {**signed,"proof":"a"*64},
                    {**signed,"reply":"b"*32}, {**signed,"other":"field"}):
        with pytest.raises(ValueError):
            live.poll(invalid)
    assert not live.sequence
    with pytest.raises(BlockRun) as unconfirmed:
        live.inspect("global",live.link,"field-notes","saved")
    assert unconfirmed.value.code == "agent_session_offline"
    live.poll(signed)
    with pytest.raises(ValueError):
        live.poll(signed)
    for scope,link in (("global","other"),("workspace:other",live.link)):
        with pytest.raises(BlockRun) as outside:
            live.inspect(scope,link,"field-notes","read")
        assert outside.value.code == "agent_session_unavailable"
    monkeypatch.setattr(live,"current",lambda:False)
    with pytest.raises(ValueError):
        live.poll(report(live,2))
    live.last_seen -= 9
    with pytest.raises(BlockRun) as stale:
        live.inspect("global",live.link,"field-notes","saved")
    assert stale.value.code == "agent_session_offline"
    live.deadline = time.monotonic()-1
    assert not live.active() and not live.requests


def test_cancelled_wait_removes_its_request(live,monkeypatch):
    live.poll(report(live,1))
    def cancelled():
        raise CancelRun()
    monkeypatch.setattr(rs.workflow_screen,"check_current_authorization",cancelled)
    with pytest.raises(CancelRun):
        live.inspect("global",live.link,"field-notes","read")
    assert not live.requests and live.active()


def test_tls_listener_accepts_signed_phone_stop(live):
    with socket.socket() as free:
        free.bind(("127.0.0.1",0))
        port = free.getsockname()[1]
    sessions = rs.ReaderSessions()
    sessions._listen(live,"127.0.0.1","127.0.0.1",port)
    sessions.session = live
    try:
        for seq,status in ((1,"ready"),(2,"stopped")):
            transport = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            transport.check_hostname = False
            transport.verify_mode = ssl.CERT_NONE
            conn = http.client.HTTPSConnection("127.0.0.1",port,context=transport,timeout=3)
            conn.connect()
            assert hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest() == live.pin
            conn.request("POST","/v1/reader",json.dumps(report(live,seq,status=status)),{"Content-Type":"application/json"})
            response = conn.getresponse()
            payload = json.loads(response.read())
            assert response.status == 200
            conn.close()
        live.thread.join(2)
        assert payload == {"closed":True} and not live.thread.is_alive()
        assert sessions.status() == {"active":False,"ended_by":"phone"}
    finally:
        sessions.stop()


def test_installation_binds_one_account_across_sessions(app, paired, fleet, monkeypatch):
    screen = link(app)
    marker, other = str(uuid.uuid4()), str(uuid.uuid4())
    with session_scope() as s:
        bound, _ = agent_screens.binding(s, "global", screen["id"])
        account = str(uuid.uuid4())
        salt = "42" * 32
        s.add(AppAccount(id=account, owner_scope="global", name="Personal", package=app_accounts.READER,
                         phone_identity=bound.identity, user_serial=bound.user_serial, salt=salt,
                         proof=app_accounts._proof(salt,marker)))
        s.flush()
        assert app_accounts.active_on_link(s,"global",bound,marker) == {account}
        assert not app_accounts.active_on_link(s,"global",bound,other)
        with pytest.raises(ValueError):
            app_accounts.linked_account(s,"workspace:other",bound,account)
    file = Path(__file__).resolve().parents[2] / "examples/template-packages/reader-agent-status-r1.devicekit.json"
    item = apply(app,"import-bundle",bundle=json.loads(file.read_text()))
    inputs = {"1.link_id":screen["id"],"1.account_id":account,"1.item_id":"field-notes","1.field":"saved"}
    flow = apply(app,"install",item=item["id"],inputs=inputs)["automation_id"]
    saved = apply(app,"save",copy=flow,name="Fresh Reader check")
    exported = app.post("/automations/library/export-bundle",json={"item":saved["id"],"slug":"fresh-reader"}).json
    assert "bundle" in exported and all(value not in json.dumps(exported["bundle"]) for value in (screen["id"],account,marker))
    assert app.get("/automations/library").json["reader_accounts"] == [{"id":account,"name":"Personal"}]
    assert not app.get("/automations/library", headers={"Workspace":"other"}).json["reader_accounts"]
    active = SimpleNamespace(active=lambda:True, account_ids={other})
    monkeypatch.setattr(Host,"reader_sessions",SimpleNamespace(session=active),raising=False)
    fleet.clear()
    first = start(app,flow)
    drain_one()
    assert get(app,first)["trigger"]["outcome"]["code"] == "app_account_changed"
    active.account_ids = {account}
    active.inspect = lambda scope,key,item,field: {"item_id":item,"state":field,"confirmed":True,
                                                   "app_version_code":5,"user_serial":screen["user_serial"]}
    second = start(app,flow)
    drain_one()
    row = get(app,second)
    assert row["status"] == "completed" and not row["trigger"].get("screen")
