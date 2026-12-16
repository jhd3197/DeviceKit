"""Read only active reminders from the assigned Reader profile and deduplicate each occurrence."""
import hashlib
import json
from pathlib import Path
import time
import uuid

import pytest
from devicekit.db import session_scope
from devicekit.models.automation import FeedArticle, FeedConnection
from devicekit.services import feed_connections, reader_reminders
from devicekit.services.run_outcomes import BlockRun
from test_automation_library import apply
from test_automation_screen import app, fleet, get, start, drain_one
from test_reader_accounts import Host, android, connected_reader, account_phone, ROUTE
from test_automation_readiness import commit, preview


def test_only_supported_metadata_is_accepted():
    key = str(uuid.uuid4())
    now = time.time()
    stamp = str(int(now*1000))
    entry = f"field-notes,{key},{stamp}"
    def parse(value):
        return reader_reminders.entries("Result: Bundle[{reminders="+value+"}]","local-profile",now,1)
    entries,stats = parse("ok|"+entry)
    assert len(entries) == 1 and entries[0]["title"] == "Reading reminder · Field Notes" and not entries[0]["url"]
    assert not stats["skipped"]["invalid"]
    assert not parse("ok")[0]
    assert parse("ok|"+entry.replace(stamp,str(int((now-4000)*1000))))[1]["skipped"]["stale"] == 1
    for invalid in ("unsupported","ok|"+entry+"|"+entry,"ok|other-app,"+key+","+stamp,"ok|title,body",
                    "ok|"+entry.replace(stamp,str(int((now+3600)*1000))),"ok|"+entry+",extra"):
        with pytest.raises(BlockRun):
            parse(invalid)
    for flag,code in (("locked","phone_locked"),("not_allowed","reader_reminders_disabled"),("profile_changed","app_account_changed")):
        with pytest.raises(BlockRun) as e:
            parse(flag)
        assert e.value.code == code


def test_package_rehearsal_consent_dedup_and_account_change(app,account_phone,android,connected_reader,monkeypatch):
    android.version = 6
    source = feed_connections.create(None,{"kind":"reader-reminders","name":"Test reminders","min_interval_minutes":1})
    bundle = json.loads((Path(__file__).resolve().parents[2]/"examples/template-packages/reader-reminders-r1.devicekit.json").read_text())
    package = apply(app,"import-bundle",bundle=bundle)
    flow = apply(app,"install",item=package["id"],inputs={"1.source_id":source["id"]})["automation_id"]
    assert app.post("/automations/"+flow+"/run",json={"device_id":"usb"}).status_code == 409
    assert commit(app,flow,preview(app,flow)).status_code == 200
    args = {"copy":flow,"name":"My reading profile"}
    inspect = app.post(ROUTE,json={**args,"mode":"inspect"}).json
    assert app.post(ROUTE,json={**args,"mode":"bind","fingerprint":inspect["fingerprint"]}).status_code == 200
    state = {"value":"not_allowed","calls":0}
    previous = Host.run_adb_command
    def read(client,args):
        if "reminders" not in args:
            return previous(client,args)
        state["calls"] += 1
        assert args[:11] == ["-t","1","shell","content","call","--user","0","--uri","content://org.devicekit.reader.account","--method","reminders"]
        nonce,proof = args[12][8:],args[14][8:]
        assert proof == hashlib.sha256((nonce+" "+account_phone.active).encode()).hexdigest()
        return "Result: Bundle[{reminders="+state["value"]+"}]"
    monkeypatch.setattr(Host,"run_adb_command",read)
    def run():
        key = start(app,flow)
        drain_one()
        return get(app,key)
    refused = run()
    assert refused["trigger"]["outcome"]["code"] == "reader_reminders_disabled",refused
    stamp = str(int(time.time()*1000))
    state["value"] = "ok|field-notes,"+str(uuid.uuid4())+","+stamp
    path = "/automations/"+flow+"/rehearsal"
    before = app.post(path,json={}).json
    key = app.post(path,json={"fingerprint":before["fingerprint"],"commit":True}).json["id"]
    drain_one()
    assert get(app,key)["step_results"][0]["result"]["would_collect"] == 1
    with session_scope() as s:
        assert s.query(FeedArticle).count() == 0 and s.get(FeedConnection,source["id"]).last_attempt_at is None
    first = run()
    assert first["status"] == "completed" and first["step_results"][0]["result"] == {"collected":1,"already_seen":0,"expired":0}
    calls = state["calls"]
    assert run()["trigger"]["outcome"]["code"] == "feed_rate_limit" and state["calls"] == calls
    with session_scope() as s:
        s.get(FeedConnection,source["id"]).last_attempt_at -= 61
    assert run()["step_results"][0]["result"]["already_seen"] == 1
    with session_scope() as s:
        assert s.query(FeedArticle).count() == 1
    account_phone.active = str(uuid.uuid4())
    assert run()["trigger"]["outcome"]["code"] == "app_account_changed"
