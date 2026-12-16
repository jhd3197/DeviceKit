"""Verify the extension SDK contract and both independent states in the Reader sample."""
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

from devicekit.db import session_scope
from devicekit.models.automation import ActionObservation
from devicekit.services.reader_action import PREFIX, READER
from devicekit_sdk import Observation, StateAction
from devicekit_sdk.state_action import BlockRun
from test_automation_reader import connected_reader
from test_automation_readiness import android, commit, preview
from test_automation_rehearsal import queue
from test_automation_screen import app, create, drain_one, fleet, get, start


def test_unsupported_version_unknown_state_and_postcondition_fail_closed():
    action = StateAction("sample_check", "Sample flag", "org.example.reader", "unset", "set", (2, 5))
    calls = []
    def run(code, observed, rehearsal=False):
        return action.run("usb", "flag", 1, code, open_item=lambda:calls.append("open"),
                          inspect=lambda confirming:Observation(observed[int(confirming)]),
                          apply=lambda _:calls.append("apply"), rehearsal=rehearsal)
    for code in (None, True, 1, 6):
        with pytest.raises(BlockRun, match="version codes"):
            run(code, [])
    assert not calls
    with pytest.raises(BlockRun, match="initial state"):
        run(2, ["uncertain"])
    assert calls == ["open"]
    with pytest.raises(ValueError, match="target state"):
        run(5, ["unset","unset"])
    assert calls == ["open","open","apply"]
    assert run(3, ["unset"], True) == {"before":"unset","after":"unset","changes":0,"would_change":True}
    assert run(4, ["set"])["changes"] == 0
    assert calls.count("apply") == 1


def test_worker_tracks_read_and_saved_independently(app, android, connected_reader, monkeypatch):
    phone = connected_reader
    saved = phone.dump_hierarchy
    marks = []
    read = set()
    def layout():
        root = ET.fromstring(saved())
        attrs = {"package":READER}
        if phone.item in read:
            attrs["resource-id"] = PREFIX+"read"
        else:
            attrs.update({"resource-id":PREFIX+"mark_read","content-desc":"Mark as read "+phone.item,
                          "enabled":"true","clickable":"true"})
        ET.SubElement(root,"node",attrs)
        return ET.tostring(root,encoding="unicode")
    def select(self, **args):
        if args["resourceId"] == PREFIX+"mark_read":
            assert args == {"resourceId":PREFIX+"mark_read","description":"Mark as read "+self.item,
                            "clickable":True,"enabled":True,"packageName":READER}
            def click(timeout):
                read.add(self.item)
                marks.append(self.item)
            return SimpleNamespace(click=click)
        return original(self, **args)
    original = type(phone).__call__
    monkeypatch.setattr(phone, "dump_hierarchy", layout)
    monkeypatch.setattr(type(phone), "__call__", select)
    monkeypatch.setattr(phone, "app_info", lambda package:{"versionCode":android.version}, raising=False)
    def recipe(action):
        return create(app, action, steps=[{"type": action, "config":{"item_id":"field-notes"}}])
    def finish(run):
        drain_one()
        return get(app,run)
    mark, check = recipe("reader_mark_read"), recipe("reader_check_read")
    assert not preview(app,mark)["readiness"]["ready"]
    denied = finish(start(app,mark,device_id="usb"))
    assert denied["trigger"]["outcome"]["code"] == "app_version_unsupported" and not phone.item
    android.version = 4
    for key in (mark,check):
        assert commit(app,key,preview(app,key)).status_code == 200
    rehearsal = finish(queue(app,mark))
    assert rehearsal["step_results"][0]["result"]["would_mark_read"] and not marks
    assert finish(start(app,check))["trigger"]["outcome"]["code"] == "reader_item_unread"
    for expected in (1,0):
        received = finish(start(app,mark))
        assert received["step_results"][0]["result"]["mark_taps"] == expected
        assert len(received["trigger"].get("effects", [])) == expected
    assert finish(start(app,check))["step_results"][0]["result"]["after"] == "read"
    assert marks == ["field-notes"] and not phone.saved
    with session_scope() as s:
        rows = s.query(ActionObservation).filter_by(action="reader_mark_read",state="verified",version_code=4).all()
        assert rows and all(row.action_name == "Mark Reader item as read" for row in rows)
