"""An administrator can diagnose a target without persisting phone or account secrets."""
import json
import time

from devicekit.services import phone_setup
from test_automation_agent_screens import paired, link
from test_automation_readiness import android
from test_automation_screen import app, fleet
from test_reader_accounts import account_phone, bound, connected_reader
from test_template_catalog import Host


ROUTE = "/automations/library/phone-setup"


def test_setup_selected_phone_and_workspace_boundaries(app, paired, account_phone, android, monkeypatch):
    _, alias = bound(app,"My Reader name")
    link(app)
    android.version = 6
    normal = Host.run_adb_command
    calls = []
    def shell(self,args):
        calls.append(args)
        if args == ["devices","-l"]:
            return "List of devices attached\nusb device usb:1-2 transport_id:1\npending unauthorized transport_id:2"
        if args[-2:] == ["getprop","ro.build.version.sdk"]:
            return "34"
        if args[-2:] == ["date","+%s"]:
            return str(int(time.time())-79)
        return normal(self,args)
    monkeypatch.setattr(Host,"run_adb_command",shell)
    def report(device=None,headers=None):
        return app.post(ROUTE,json={"device":device} if device else {},headers=headers)
    assert report(headers={"Actor":"legacy"}).status_code == 403 and not calls
    inventory = report()
    assert inventory.headers["Cache-Control"] == "no-store"
    assert inventory.json["devices"][0] == {"id":"usb","transport":"USB","state":"device"}
    assert inventory.json["paired"][0]["heartbeat"] == "recent"
    assert report("pending").json["selection"]["state"] == "unauthorized"
    assert report("absent").json["selection"]["state"] == "missing"
    assert all(args == ["devices","-l"] for args in calls)
    result = report("usb").json
    assert result["selection"]["clock_offset_seconds"] < -70
    assert result["selection"]["supported_versions"] == {"mark_read":True,"agent_item_check":True,"reminder_collection":True}
    assert result["selection"]["reader_profile"] == "verified" and result["selection"]["profile_names"] == [alias["name"]]
    text = json.dumps(result)
    assert account_phone.active not in text and paired.key not in text and "physical-A" not in text
    other = report("usb",{"Workspace":"unrelated"}).json
    assert other["paired"] == [] and other["selection"]["profile_names"] == [] and other["selection"]["reader_profile"] == "unnamed"
    calls.clear()
    android.locked = True
    assert report("usb").json["selection"]["reader_profile"] == "phone_not_ready"
    assert not any("content" in args for args in calls)


def test_unavailable_or_empty_adb_inventory():
    class Missing:
        def run_adb_command(self, args):
            raise FileNotFoundError()
    assert phone_setup.inventory(Missing()) == ("unavailable",[])
    class Empty:
        def run_adb_command(self, args):
            return "List of devices attached\n"
    assert phone_setup.inventory(Empty()) == ("available",[])
