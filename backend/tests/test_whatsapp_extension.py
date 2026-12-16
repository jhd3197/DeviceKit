"""devicekit-whatsapp: the daily WhatsApp sender on the plan-18 app-driver model.

The phone is faked at the host: ``am start`` with an ``api.whatsapp.com/send`` link fills a fake
composer the way WhatsApp does, and a fake uiautomator2 device answers the resource-id lookups. So
the send flow, every refusal before the Send tap, the unconfirmed-send path, the version policy and
the daily job's ledger all run without a phone. Live driving is checked separately on hardware.
"""
import os
import shutil
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, parse_qs

import pytest
from flask import Flask

import devicekit_sdk
from devicekit.mixins.extensions import ExtensionsMixin, _EXTENSIONS_PKG_DIR
from devicekit.mixins.automation import AutomationMixin
from devicekit.mixins.fleet_query import FleetQueryMixin
from devicekit.mixins.jobs import JobsMixin
from devicekit.mixins.notifications import NotificationsMixin
from devicekit.mixins.prompture_agent import build_device_tools

SLUG = "devicekit-whatsapp"
PKG = "com.whatsapp.w4b"
DEV = "R9TT311P25N"
PHONE = "584121234567"
TEXT = "*Las piezas del día* — sábado 12 dic\n\n▪ Una noticia.\n\nLas piezas completas 👉 https://tunotica.com/"


class _El:
    def __init__(self, phone, rid=None, text=None):
        self.p, self.rid, self.txt = phone, rid, text

    def _name(self):
        return self.rid.split(":id/")[-1] if self.rid else None

    def exists(self, timeout=0):
        if self.p.package != PKG:
            return False
        if self.txt is not None:
            return self.txt in self.p.screen
        return self._name() in self.p.ids

    def get_text(self):
        return self.p.composer if self._name() == "entry" else ""

    @property
    def count(self):
        return self.p.screen.count(self.txt) if self.txt is not None else int(self.exists())

    def click(self):
        self.p.clicks.append(self._name() or self.txt)
        if self._name() == "send":
            self.p.sent.append(self.p.composer)
            if not self.p.stuck:
                self.p.composer = ""
        elif self.txt == "Updates":
            self.p.screen = list(self.p.channels)
        elif self.txt in self.p.channels:
            self.p.ids = {"entry", "send"}
            self.p.selected_channel = self.txt
            self.p.activity = "com.whatsapp.newsletter.NewsletterActivity"

    def clear_text(self):
        self.p.composer = ""

    def set_text(self, value):
        self.p.composer = value


class _Phone:
    """What the fake WhatsApp shows."""

    def __init__(self):
        self.version = "2.26.48.77"
        self.composer = ""
        self.ids = set()
        self.screen = []
        self.activity = "com.whatsapp.HomeActivity"
        self.package = PKG                 # the app in front
        self.dialog = False                # the "not on WhatsApp" box is still up in WhatsApp
        self.last = None
        self.cut = None                    # the link fills only this many characters
        self.clicks, self.sent, self.links = [], [], []
        self.stuck = False                 # Send tapped but the composer does not empty
        self.not_on_whatsapp = False
        self.registered = True
        self.locked = False
        self.channels = ["Tunotica"]

    def go_home(self):
        if self.package == PKG:
            self.last = self.activity      # what a plain launch resumes
        self.package, self.activity = "com.sec.android.app.launcher", "Launcher"

    def open_home(self):
        self.package, self.activity = PKG, "com.whatsapp.home.ui.HomeActivity"
        self.screen, self.ids, self.dialog = ["Chats", "Updates"], {"bottom_nav"}, False

    def open_link(self, url):
        self.links.append(url)
        if self.package == PKG and self.dialog:
            # Seen on 2.26.48.77: with the box still in front, the link lands on WhatsApp's home.
            self.activity, self.ids, self.screen = "com.whatsapp.home.ui.HomeActivity", set(), ["Chats"]
            return
        self.package = PKG
        if not self.registered:
            self.activity = "com.whatsapp.registration.app.EULA"
            return
        if self.not_on_whatsapp:
            self.screen = ["The phone number +58 412 isn't on WhatsApp."]
            self.dialog = True
            return
        q = parse_qs(urlparse(url).query)
        self.composer = q.get("text", [""])[0][:self.cut]
        self.ids = {"entry", "send"}
        self.activity = "com.whatsapp.Conversation"


class _Dev:
    def __init__(self, phone):
        self.p = phone

    def __call__(self, resourceId=None, text=None, description=None):
        return _El(self.p, rid=resourceId, text=text if text is not None else description)

    def dump_hierarchy(self):
        from xml.etree.ElementTree import Element, SubElement, tostring
        root = Element("hierarchy")
        for title in self.p.screen:
            SubElement(root,"node",text=title)
        if self.p.activity == "com.whatsapp.newsletter.NewsletterActivity":
            for rid, value in (("conversation_contact_name",self.p.selected_channel),("newsletter_icon",""),("entry",self.p.composer)):
                SubElement(root,"node",{"text":value,"resource-id":PKG+":id/"+rid,"package":PKG,"visible-to-user":"true"})
        return tostring(root,encoding="unicode")

    def app_current(self):
        return {"package": self.p.package, "activity": self.p.activity}

    def app_start(self, package):
        # A plain launch resumes the last screen: after a chat link, that chat (no tab bar).
        if self.p.last == "com.whatsapp.Conversation":
            self.p.package, self.p.activity, self.p.screen = PKG, self.p.last, []
            return
        self.p.open_home()


class _Host(ExtensionsMixin, AutomationMixin, FleetQueryMixin, JobsMixin, NotificationsMixin):
    def __init__(self):
        self.phone = _Phone()
        self.notify_calls = []
        self.serials = [DEV]

    def broadcast(self, *a, **k):
        pass

    def notify_event(self, event_key, **kwargs):
        self.notify_calls.append((event_key, kwargs))
        return super().notify_event(event_key, **kwargs)

    def get_devices(self):
        return []

    def get_connected_devices(self):
        return list(self.serials)

    def get_device(self, device_id):
        return _Dev(self.phone)

    def press_action(self, action, device_id):
        self.phone.clicks.append(f"press:{action}")
        if action == "home":
            self.phone.go_home()

    def run_adb_command(self, args, device=None):
        joined = " ".join(args) if isinstance(args, list) else args
        if "dumpsys package" in joined:
            return f"versionName={self.phone.version}\n" if self.phone.version else ""
        if "dumpsys window" in joined:
            return f"isKeyguardShowing={'true' if self.phone.locked else 'false'}"
        if "KEYCODE_HOME" in joined:
            self.phone.go_home()
        if "resolve-activity" in joined:
            return f"priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=true\n{PKG}/com.whatsapp.Main"
        if "am start" in joined and f"-n {PKG}/com.whatsapp.Main" in joined:
            self.phone.open_home()
        if "am start" in joined and "-d" in joined:
            url = joined.split("-d ", 1)[1].split(" -p ")[0].strip("'")
            self.phone.open_link(url)
        return ""


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    from devicekit.jobs import registry
    before = set(os.listdir(_EXTENSIONS_PKG_DIR)) if os.path.isdir(_EXTENSIONS_PKG_DIR) else set()
    monkeypatch.setattr("time.sleep", lambda s: None)
    yield
    after = set(os.listdir(_EXTENSIONS_PKG_DIR)) if os.path.isdir(_EXTENSIONS_PKG_DIR) else set()
    for name in after - before:
        if name != "__init__.py":
            shutil.rmtree(os.path.join(_EXTENSIONS_PKG_DIR, name), ignore_errors=True)
    AutomationMixin._ext_step_types.clear()
    registry.clear()


def _client(**config):
    c = _Host()
    c.init_extensions()
    c._flask_app = Flask(__name__)
    devicekit_sdk.set_host(c)
    c.install_builtin_extension(SLUG)
    cfg = {"feed_url": "https://pro.example/api/v1/admin/whatsapp", "feed_token": "tok",
           "recipients": "Tía: +58 412 123 4567", "timezone": "America/Caracas",
           "send_time": "07:00", "daily_enabled": True}
    cfg.update(config)
    c.update_extension_config(SLUG, cfg)
    return c


def _mod(name):
    return __import__(f"devicekit.extensions.devicekit_whatsapp.{name}", fromlist=[name])


def _feed(monkeypatch, available=True, text=TEXT, status=200, generated_at=None, data_at=None):
    driver = _mod("driver")
    calls = []

    class _Resp:
        status_code = status

        def json(self):
            return {"success": True, "data": {"generated_at": generated_at, "posts": [
                {"key": "piezas", "available": available, "text": text, "data_at": data_at,
                 "reason": None if available else "Sunday: no digest"},
                {"key": "sismo", "available": False, "text": None, "reason": "no quake"},
            ]}}

    def _get(url, headers=None, timeout=None):
        calls.append((url, headers))
        return _Resp()

    monkeypatch.setattr(driver.requests, "get", _get)
    return calls


def _utc(h, m=0):
    # Caracas is UTC-4 all year: 07:00 Caracas = 11:00 UTC.
    return datetime(2026, 12, 12, h, m, tzinfo=timezone.utc)


@pytest.mark.parametrize("available,age,status,code", [
    (True, 0, "completed", "dry_run_completed"), (False, 0, "skipped", "post_unavailable"),
    (True, 2, "blocked", "stale_edition"), (True, None, "blocked", "undated_edition"),
])
def test_remote_template_worker_never_sends(fresh_db, tmp_path, monkeypatch, available, age, status, code):
    import json
    import uuid
    from devicekit.jobs.consumer import JobConsumer
    from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG
    from devicekit.queue_bus.service import QueueBusService
    from devicekit.template_api import approval, _submit
    from devicekit.services.template_catalog import catalog, install, preview
    from template_host import reviewed_copy

    c = _client(channel_name="Tunotica", device_id=DEV, daily_enabled=False, dry_run=False)
    c.init_jobs()
    QueueBusService.ensure_queue(GROUP_SLUG, QUEUE_SLUG)
    now = datetime.now(timezone.utc)
    fetches = _feed(monkeypatch, available=available, generated_at=now.isoformat(),
                    data_at=(now - timedelta(days=age)).isoformat() if age is not None else None)
    if code != "dry_run_completed":
        monkeypatch.setattr(c, "screen_connection", lambda *args: pytest.fail("Unexpected phone probe"), raising=False)
    typed = []
    original_set_text = _El.set_text

    def record_text(element, value):
        typed.append(value)
        original_set_text(element, value)

    monkeypatch.setattr(_El, "set_text", record_text)
    slug = "tunotica-channel-dry-run"
    entry = catalog()[slug]
    plan = preview(c, slug, entry, {})
    assert not plan["blockers"] and "feed_token" not in json.dumps(plan)
    result, installed_status = install(c, slug, entry, {}, plan["fingerprint"], None)
    assert installed_status == 201
    doc = reviewed_copy(result["id"], plan["fingerprint"])
    client = {"id": str(uuid.uuid4()), "ip": "127.0.0.1", "hash": "0"*64, "templates": ["test"]}
    grants = {"test": approval("test", doc)}
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps({"clients": {"pc": client}, "templates": grants}), encoding="utf-8")
    key = str(uuid.uuid4())

    def submit():
        return _submit(client, grants, "test", key, policy_path=policy_path)

    assert submit().status_code == 202
    message, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
    JobConsumer().process_message(message)
    result = json.loads(submit().body)
    assert result["status"] == status and result["result"] == code
    assert result["dry_run"] is True
    assert "send" not in c.phone.clicks and c.phone.sent == [] and not c.phone.composer
    assert typed == ([TEXT] if code == "dry_run_completed" else [])
    assert len(fetches) == 1


def install_channel_package(c, *, channel=None):
    import json
    from pathlib import Path
    from devicekit.services import phone_library, template_bundles
    path = Path(__file__).resolve().parents[2] / "examples/template-packages/tunotica-channel-r4.devicekit.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    args = {"bundle": bundle}
    preview = template_bundles.transfer(c, None, args, exporting=False)
    assert preview["origin"]["requires"]["whatsapp_post_channel"]["version"] == "1.5.0"
    imported = template_bundles.transfer(c, None, {**args, "commit": True, "fingerprint": preview["fingerprint"]},
                                         exporting=False)
    args = {"item": imported["id"], "device": DEV}
    if channel:
        args["inputs"] = {"1.channel":channel}
    plan = phone_library.template(c, None, args, install=True)
    copy = phone_library.template(c, None, {**args, "commit": True, "fingerprint": plan["fingerprint"]}, install=True)
    return copy["automation_id"]


def test_portable_channel_package_uses_local_driver_and_never_sends(fresh_db, monkeypatch):
    from devicekit.jobs.consumer import JobConsumer
    from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG
    from devicekit.queue_bus.service import QueueBusService
    c = _client(daily_enabled=False, channel_name="Tunotica", dry_run=False)
    c.init_jobs()
    copy = install_channel_package(c)
    stamp = datetime.now(timezone.utc).isoformat()
    _feed(monkeypatch, generated_at=stamp, data_at=stamp)
    run = c.execute_automation(copy, None)
    message, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
    JobConsumer().process_message(message)
    result = c.get_automation_run(run["id"])
    assert result["status"] == "completed"
    assert "send" not in c.phone.clicks and not c.phone.sent and not c.phone.composer


@pytest.mark.parametrize("change", [None, "profile", "version", "feed", "handler", "activate_send", "missing_receipt",
                                    "reconnected", "legacy_reconnected", "during_feed"])
def test_installed_remote_channel_rechecks_the_approved_destination_phone_and_driver(fresh_db, monkeypatch, tmp_path, change):
    from starlette.testclient import TestClient
    import template_policy
    from devicekit.db import session_scope
    from devicekit.models import Automation, AutomationRun
    from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG
    from devicekit.queue_bus.service import QueueBusService
    from devicekit.services import phone_readiness, remote_packages, workflow_screen
    from devicekit.template_api import make_app
    from test_automation_screen import drain_one
    from test_template_api import headers, principal

    c = _client(daily_enabled=False, channel_name="A different default", dry_run=False)
    c.init_jobs()
    QueueBusService.ensure_queue(GROUP_SLUG, QUEUE_SLUG)
    copy = install_channel_package(c, channel="Tunotica")
    facts = {"user":0, "version":102, "connection":"1"}
    monkeypatch.setattr(c, "screen_connection", lambda _: ("physical-a",facts["connection"]), raising=False)
    def inspect(_, device, connection, packages=(), **options):
        return {"android_user":facts["user"],"foreground_user":facts["user"],"user_serial":11,
                "packages":{package:facts["version"] for package in packages},"ready":True,"blockers":[],
                "awake":True,"locked":False}
    monkeypatch.setattr(phone_readiness,"inspect",inspect)
    path = tmp_path/"policy.json"
    template_policy.save(path,{"templates":{},"clients":{"pc":principal(names=("daily",))}})
    def review(**extra):
        return remote_packages.local_review(c,{"workflow":copy,**extra},tmp_path)
    with pytest.raises(ValueError, match="assign"):
        review()
    plan = workflow_screen.assign(c,copy,None,DEV,"fixed",preview=True)
    workflow_screen.assign(c,copy,None,DEV,"fixed",profile_key=plan["fingerprint"])
    viewed = review()
    assert viewed["phone"]["packages"] == {PKG:102}
    assert viewed["summary"]["actions"][0]["destination"] == "Tunotica"
    review(name="daily", fingerprint=viewed["fingerprint"])
    assert viewed["reconnect"] == "same_phone_and_profile"
    if change == "legacy_reconnected":
        stored = template_policy.read(path)
        del stored["templates"]["daily"]["package"]["reconnect"]
        template_policy.save(path,stored)
    if change in ("reconnected","legacy_reconnected"):
        facts["connection"] = "2"
    http = TestClient(make_app(path,runtime=c),base_url="https://testserver")
    request = headers()
    queued = http.post("/v1/templates/daily/runs",headers=request)
    assert queued.status_code == 202, queued.text
    stamp = datetime.now(timezone.utc).isoformat()
    reads = _feed(monkeypatch, generated_at=stamp, data_at=stamp)
    if change == "during_feed":
        read = _mod("driver").read_edition
        def then_reconnect(*args,**kwargs):
            edition = read(*args,**kwargs)
            facts["connection"] = "2"
            return edition
        monkeypatch.setattr(_mod("driver"),"read_edition",then_reconnect)
    if change == "profile":
        facts["user"] += 1
    if change == "version":
        facts["version"] += 1
    if change == "feed":
        c.update_extension_config(SLUG,{"feed_url":"https://changed.example/edition"})
        refused = http.post("/v1/templates/daily/runs",headers=headers())
        assert refused.status_code == 409 and refused.json()["error"] == "approval_changed"
    if change == "handler":
        old = c.step_type_registry()["whatsapp_post_channel"]
        monkeypatch.setitem(c._ext_step_types,"whatsapp_post_channel",{**old,"driver_build":"0"*64})
    if change == "missing_receipt":
        monkeypatch.setattr(_mod("driver"), "post_channel", lambda *args, **kwargs: {"adapter":"fixture","version":"2.26","channel":"Tunotica","dry_run":True})
    if change == "activate_send":
        with session_scope() as s:
            row = s.get(Automation,copy)
            step, = row.steps
            row.steps = [{**step,"config":{**step["config"],"dry_run":"no"}}]
    drain_one()
    received = http.post("/v1/templates/daily/runs",headers=request)
    assert received.status_code == 200
    result = received.json()
    expected = {None:"dry_run_completed", "reconnected":"dry_run_completed", "during_feed":"phone_disconnected",
                "missing_receipt":"check_draft"}.get(change, "approval_changed")
    assert result["result"] == expected, result
    if expected == "dry_run_completed":
        assert result["draft_cleared"] and result["sent"] is False
    if change == "missing_receipt":
        assert result["status"] == "blocked" and result["needs_review"] and "sent" not in result
    assert result["dry_run"] and result["run_id"] == queued.json()["run_id"]
    assert len(reads) == int(change in (None, "reconnected", "during_feed", "missing_receipt")) and not c.phone.sent
    assert all(secret not in received.text for secret in ("Tunotica",DEV,PKG,TEXT))
    with session_scope() as s:
        row = s.get(AutomationRun,result["run_id"])
        assert row.automation_id == copy
        effects = row.trigger.get("effects",[])
        if expected != "dry_run_completed":
            assert not effects
        else:
            assert len(effects) == 1 and effects[0]["temporary_draft"] and effects[0]["state"] == "confirmed"


def test_edition_checker_runs_on_host_and_reports_local_day(fresh_db, monkeypatch):
    from devicekit.jobs.consumer import JobConsumer
    from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG
    from devicekit.queue_bus.service import QueueBusService
    from devicekit.services.template_catalog import catalog, install, preview
    c = _client(daily_enabled=False)
    c.init_jobs()
    monkeypatch.setattr(c, "screen_connection", lambda *args: pytest.fail("Unexpected phone probe"), raising=False)
    stamp = datetime.now(timezone.utc).isoformat()
    _feed(monkeypatch, generated_at=stamp, data_at=stamp)
    slug = "tunotica-edition-check"
    entry = catalog()[slug]
    plan = preview(c, slug, entry, {})
    assert plan["host_only"] and not plan["blockers"] and plan["remote_eligible"]
    copy, _ = install(c, slug, entry, {}, plan["fingerprint"], None)
    run = c.execute_automation(copy["id"], None)
    message, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
    JobConsumer().process_message(message)
    saved = c.get_automation_run(run["id"])
    assert saved["status"] == "completed" and saved["device_id"] is None
    assert "'state': 'current'" in saved["step_results"][0]["output"]
    assert TEXT not in saved["step_results"][0]["output"]


@pytest.mark.parametrize("can_clear", [True, False])
def test_rehearsal_of_live_configured_channel_forces_draft_cleanup(fresh_db, monkeypatch, can_clear):
    from devicekit.jobs.consumer import JobConsumer
    from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG
    from devicekit.queue_bus.service import QueueBusService
    from devicekit.services.rehearsal import request_run
    client = _client(daily_enabled=False, channel_name="Tunotica", dry_run=False)
    client.init_jobs()
    if not can_clear:
        monkeypatch.setattr(_El, "clear_text", lambda _: None)
    stamp = datetime.now(timezone.utc).isoformat()
    _feed(monkeypatch, generated_at=stamp, data_at=stamp)
    flow = client.create_automation("Rehearsal", steps=[{"id": "post", "type": "whatsapp_post_channel",
                                   "config": {"post_key": "piezas", "dry_run": "no"}}])
    plan, code = request_run(client, flow, {"device_id": DEV})
    assert code == 200 and plan["blockers"] == [] and not client.phone.clicks
    run, code = request_run(client, flow, {"device_id": DEV, "commit": True, "fingerprint": plan["fingerprint"]})
    assert code == 201
    msg, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
    JobConsumer().process_message(msg)
    result = client.get_automation_run(run["id"])
    receipt, = result["trigger"]["effects"]
    assert "send" not in client.phone.clicks and not client.phone.sent and receipt["temporary_draft"]
    if not can_clear:
        assert result["status"] == "failed" and result["review_state"] == "open"
        assert receipt["state"] == "unconfirmed" and client.phone.composer == TEXT
        return
    assert result["status"] == "completed" and "'draft_cleared': True" in result["step_results"][0]["output"]
    assert receipt["state"] == "confirmed" and receipt["temporary_draft"]
    assert "send" not in client.phone.clicks and not client.phone.sent and not client.phone.composer


def test_edition_uses_source_day_and_accepts_legacy_undated_feeds(fresh_db):
    _client()
    edition = _mod("edition")
    now = _utc(4, 5).astimezone(_mod("daily").zone("America/Caracas"))
    post = {"key": "piezas", "available": True, "text": "example"}
    assert edition.assess({}, post, now)["state"] == "undated"
    assert edition.assess({}, post, now, True)["state"] == "undated_edition"
    feed = {"generated_at": now.isoformat()}
    post["data_at"] = _utc(3, 58).isoformat()
    assert edition.assess(feed, post, now)["state"] == "stale_edition"
    for invalid in ("n/a", "2026-12-12T04:00:00", _utc(5).isoformat()):
        post["data_at"] = invalid
        assert edition.assess(feed, post, now)["state"] == "invalid_edition"
    post.update(available=False)
    assert edition.assess(feed, post, now)["state"] == "post_unavailable"


# --------------------------------------------------------------------------- install
def test_installs_and_contributes(fresh_db):
    c = _client()
    assert c.get_extension(SLUG)["status"] == "active"
    st = c.get_step_types()
    for t in ("whatsapp_send", "whatsapp_post_channel", "whatsapp_status"):
        assert t in st
    tools = build_device_tools(c, DEV)._tools
    assert tools["devicekit_whatsapp__send"].metadata["is_write"] is True
    assert tools["devicekit_whatsapp__preview"].metadata["is_write"] is False
    assert "ext_devicekit_whatsapp_sent" in devicekit_sdk.db.Base.metadata.tables
    scheds = c.list_scheduled_jobs(owner_type="extension", owner_id=SLUG)
    assert [s["name"] for s in scheds] == ["devicekit-whatsapp-daily"]
    assert c.get_extension(SLUG)["manifest"]["device_requirements"]["package"] == PKG


def test_fresh_install_is_dry_run(fresh_db):
    _client()
    assert _mod("driver").dry_run() is True


# --------------------------------------------------------------------------- recipients
def test_parse_recipients(fresh_db):
    _client()
    driver = _mod("driver")
    got = driver.parse_recipients("Tía Carmen: +58 412-123-4567\n+1 (305) 555 0100, 0058 412 1234567")
    assert got == [{"name": "Tía Carmen", "phone": "584121234567"}, {"name": "", "phone": "13055550100"}]
    with pytest.raises(ValueError):
        driver.phone_digits("12345")


# --------------------------------------------------------------------------- send flow
def test_dry_run_types_then_clears(fresh_db):
    c = _client()
    r = _mod("driver").send_direct(DEV, "+58 412 123 4567", TEXT)
    assert r["dry_run"] is True and r["version"] == "2.26.48.77" and r["adapter"] == "2.25-2.26"
    assert "send" not in c.phone.clicks and c.phone.sent == []
    assert c.phone.composer == ""
    link = c.phone.links[0]
    assert "phone=584121234567" in link and " " not in link and "\n" not in link


def test_live_send_taps_and_confirms(fresh_db):
    c = _client(dry_run=False)
    r = _mod("driver").send_direct(DEV, PHONE, TEXT)
    assert r["dry_run"] is False
    assert c.phone.sent == [TEXT] and c.phone.composer == ""
    assert c.phone.clicks[-1] == "press:home"


def test_unconfirmed_send_raises_unverified(fresh_db, monkeypatch):
    c = _client(dry_run=False)
    monkeypatch.setattr(_mod("adapters"), "CONFIRM_TIMEOUT", 0.05)
    c.phone.stuck = True
    with pytest.raises(_mod("adapters").SendUnverified):
        _mod("driver").send_direct(DEV, PHONE, TEXT)
    assert len(c.phone.sent) == 1


@pytest.mark.parametrize("setup, message", [
    (lambda p: setattr(p, "registered", False), "not set up"),
    (lambda p: setattr(p, "not_on_whatsapp", True), "not on WhatsApp"),
    (lambda p: setattr(p, "locked", True), "locked"),
    (lambda p: setattr(p, "cut", 40), "does not hold the whole message"),
])
def test_refuses_before_tapping(fresh_db, setup, message):
    from devicekit_sdk import appdriver
    c = _client(dry_run=False)
    setup(c.phone)
    with pytest.raises(appdriver.AppDriverError) as e:
        _mod("driver").send_direct(DEV, PHONE, TEXT)
    assert message in str(e.value)
    assert c.phone.sent == []


def test_bad_number_does_not_catch_the_next_link(fresh_db, monkeypatch):
    """On the phone, the "not on WhatsApp" box left in front made the next chat link land on
    WhatsApp's home screen. A refusal now goes home, and every link starts with WhatsApp in the
    background, even if something brought the box back to the front."""
    from devicekit_sdk import appdriver
    c = _client()
    adapters, driver = _mod("adapters"), _mod("driver")
    monkeypatch.setattr(adapters, "ENTRY_TIMEOUT", 0.2)
    monkeypatch.setattr(adapters, "LAUNCH_WAIT", 0.2)
    c.phone.not_on_whatsapp = True
    with pytest.raises(appdriver.AppDriverError, match="not on WhatsApp"):
        driver.send_direct(DEV, "+1 305 555 0100", TEXT)
    assert c.phone.package != PKG and c.phone.dialog
    c.phone.not_on_whatsapp = False
    c.phone.package = PKG
    r = driver.send_direct(DEV, PHONE, TEXT)
    assert r["steps"][1] == "opened the chat link" and r["steps"][2] == "chat composer open"


def test_version_policy(fresh_db):
    from devicekit_sdk import appdriver
    c = _client(dry_run=False, max_app_version="2.26.48")
    c.phone.version = "2.26.49.3"
    with pytest.raises(appdriver.VersionPolicyError):
        _mod("driver").send_direct(DEV, PHONE, TEXT)
    c.phone.version = "2.27.1.0"
    with pytest.raises(appdriver.AppVersionUnsupported):
        _mod("driver").send_direct(DEV, PHONE, TEXT)
    c.phone.version = None
    with pytest.raises(appdriver.AppNotInstalled):
        _mod("driver").send_direct(DEV, PHONE, TEXT)
    assert c.phone.links == [] and c.phone.sent == []


def test_post_channel(fresh_db):
    c = _client(dry_run=False, channel_name="Tunotica")
    r = _mod("driver").post_channel(DEV, TEXT)
    assert r["channel"] == "Tunotica" and c.phone.sent == [TEXT]



@pytest.mark.parametrize("entry_text, show_mic, show_send, title, expected", [
    ("Write an update", True, False, "Tunotica", True),
    ("Write an update", False, True, "Tunotica", False),
    ("Write an update", True, True, "Tunotica", False),
    ("Write an update", True, False, "Other", False),
    ("My draft", True, False, "Tunotica", False),
])
@pytest.mark.parametrize("channel_marker", ["newsletter_icon", "newsletter_message_view_count"])
def test_channel_empty_prompt(fresh_db, entry_text, show_mic, show_send, title, expected, channel_marker):
    from types import SimpleNamespace
    from xml.etree.ElementTree import Element, SubElement, tostring

    _client(channel_name="Tunotica")
    root = Element("hierarchy")
    controls = {"entry": entry_text, "conversation_contact_name": title, channel_marker: ""}
    if show_mic:
        controls["voice_note_btn"] = ""
    if show_send:
        controls["send"] = ""
    for name, text in controls.items():
        SubElement(root, "node", {"resource-id": f"{PKG}:id/{name}", "text": text,
                                 "visible-to-user": "true", "enabled": "true"})
    ui = SimpleNamespace(rid=lambda name: f"{PKG}:id/{name}",
                         d=SimpleNamespace(dump_hierarchy=lambda: tostring(root)))
    ctx = SimpleNamespace(vars={"channel": "Tunotica"})
    assert _mod("adapters").composer_empty(ctx, ui, entry_text) is expected


def test_channel_preserves_existing_draft(fresh_db):
    from devicekit_sdk.appdriver import AppDriverError
    c = _client(channel_name="Tunotica")
    c.phone.composer = "personal draft"
    with pytest.raises(AppDriverError, match="not empty"):
        _mod("driver").post_channel(DEV, TEXT, dry=True)
    assert c.phone.composer == "personal draft" and not c.phone.sent


def test_wrong_channel_fails_before_edit_and_destination_change_preserves_draft(fresh_db,monkeypatch):
    from devicekit_sdk.appdriver import AppDriverError
    c = _client(channel_name="Tunotica")
    original = _Dev.dump_hierarchy
    def other_header(ui):
        return original(ui).replace('text="Tunotica" resource-id=', 'text="Different channel" resource-id=')
    monkeypatch.setattr(_Dev,"dump_hierarchy",other_header)
    with pytest.raises(AppDriverError,match="selected channel"):
        _mod("driver").post_channel(DEV,TEXT,dry=True)
    assert not c.phone.sent and not c.phone.composer
    monkeypatch.setattr(_Dev,"dump_hierarchy",original)
    def switched(entry, value):
        entry.p.composer = value
        entry.p.selected_channel = "Different channel"
    monkeypatch.setattr(_El,"set_text",switched)
    with pytest.raises(AppDriverError,match="selected channel"):
        _mod("driver").post_channel(DEV,TEXT,dry=True)
    assert c.phone.composer == TEXT and not c.phone.sent


def test_channel_refuses_unreadable_composer(fresh_db, monkeypatch):
    from devicekit_sdk.appdriver import AppDriverError
    c = _client(channel_name="Tunotica")
    def broken(element):
        raise OSError()
    monkeypatch.setattr(_El, "get_text", broken)
    with pytest.raises(AppDriverError, match="cannot read"):
        _mod("driver").post_channel(DEV, TEXT, dry=True)
    assert c.phone.composer == "" and not c.phone.sent


def test_rehearsal_requires_verified_clear(fresh_db, monkeypatch):
    from devicekit_sdk.appdriver import AppDriverError
    c = _client(channel_name="Tunotica")
    monkeypatch.setattr(_El, "clear_text", lambda _: None)
    with pytest.raises(AppDriverError, match="could not verify"):
        _mod("driver").post_channel(DEV, TEXT, dry=True)
    assert c.phone.composer == TEXT and not c.phone.sent


def test_busy_phone_refuses_concurrent_whatsapp_flow(fresh_db, monkeypatch):
    from devicekit_sdk.appdriver import AppDriverError
    c = _client(channel_name="Tunotica")
    driver = _mod("driver")
    monkeypatch.setattr(driver, "_busy", {DEV})
    with pytest.raises(AppDriverError, match="already using"):
        driver.post_channel(DEV, TEXT, dry=True)
    assert not c.phone.clicks


def test_driver_refusal_cannot_press_home_on_reconnected_phone(fresh_db, monkeypatch):
    from devicekit_sdk.appdriver import AppDriverError
    c = _client(channel_name="Tunotica")
    generation = ["1"]
    monkeypatch.setattr(c, "screen_connection", lambda device: ("physical", generation[0]), raising=False)
    original = c.run_adb_command
    def disconnect(command, device=None):
        if "dumpsys window" in command:
            generation[0] = "2"
            raise AppDriverError("lost original screen")
        return original(command, device=device)
    monkeypatch.setattr(c, "run_adb_command", disconnect)
    with pytest.raises(AppDriverError, match="connection changed"):
        _mod("driver").post_channel(DEV, TEXT, dry=True)
    assert "press:home" not in c.phone.clicks


def test_post_channel_after_a_chat(fresh_db):
    """On the phone a plain launch resumed the chat the last link opened, where the tab bar is
    hidden. The channel flow starts WhatsApp on its home screen instead."""
    c = _client(dry_run=False, channel_name="Tunotica")
    driver = _mod("driver")
    driver.send_direct(DEV, PHONE, TEXT)
    r = driver.post_channel(DEV, "Canal: " + TEXT)
    assert r["steps"][1] == "opened channel 'Tunotica'"
    assert c.phone.sent == [TEXT, "Canal: " + TEXT]


def test_device_resolution(fresh_db):
    from devicekit_sdk import appdriver
    c = _client()
    driver = _mod("driver")
    assert driver.resolve_device() == DEV
    c.serials = [DEV, "other"]
    with pytest.raises(appdriver.AppDriverError):
        driver.resolve_device()
    c.update_extension_config(SLUG, {"device_id": "other"})
    assert driver.resolve_device() == "other"


# --------------------------------------------------------------------------- daily job
def test_daily_waits_then_sends_once(fresh_db, monkeypatch):
    c = _client(dry_run=False)
    calls = _feed(monkeypatch)
    daily = _mod("daily")
    assert daily.run(now=_utc(10, 59))["status"] == "waiting"
    assert calls == []
    out = daily.run(now=_utc(11, 5))
    assert out["status"] == "ran" and out["results"][0]["status"] == "sent"
    assert calls[0][1]["Authorization"] == "Bearer tok"
    assert daily.run(now=_utc(11, 10))["status"] == "done"
    assert len(c.phone.sent) == 1
    assert daily.run(now=_utc(13, 6))["status"] == "window_closed"


def test_daily_disabled_and_not_available(fresh_db, monkeypatch):
    c = _client(daily_enabled=False, dry_run=False)
    _feed(monkeypatch, available=False)
    daily = _mod("daily")
    assert daily.run(now=_utc(11, 5))["status"] == "disabled"
    c.update_extension_config(SLUG, {"daily_enabled": True})
    out = daily.run(now=_utc(11, 5))
    assert out["status"] == "not_available" and "Sunday" in out["reason"]
    assert c.phone.links == []


def test_dry_run_rows_do_not_block_live(fresh_db, monkeypatch):
    c = _client()
    _feed(monkeypatch)
    daily = _mod("daily")
    assert daily.run(now=_utc(11, 5))["results"][0]["status"] == "dry_run"
    assert daily.run(now=_utc(11, 10))["status"] == "done"
    c.update_extension_config(SLUG, {"dry_run": False})
    assert daily.run(now=_utc(11, 15))["results"][0]["status"] == "sent"
    assert len(c.phone.sent) == 1


def test_failed_retries_and_notifies_once(fresh_db, monkeypatch):
    c = _client(dry_run=False)
    _feed(monkeypatch)
    c.phone.registered = False
    daily = _mod("daily")
    assert daily.run(now=_utc(11, 5))["results"][0]["status"] == "failed"
    assert daily.run(now=_utc(11, 10))["results"][0]["status"] == "failed"
    assert [k for k, _ in c.notify_calls].count("whatsapp.send.failed") == 1
    c.phone.registered = True
    assert daily.run(now=_utc(11, 15))["results"][0]["status"] == "sent"


def test_unverified_is_never_retried(fresh_db, monkeypatch):
    c = _client(dry_run=False, recipients="+58 412 123 4567, +58 414 765 4321")
    _feed(monkeypatch)
    monkeypatch.setattr(_mod("adapters"), "CONFIRM_TIMEOUT", 0.05)
    c.phone.stuck = True
    daily = _mod("daily")
    out = daily.run(now=_utc(11, 5))
    assert [r["status"] for r in out["results"]] == ["unverified"]   # stopped before the second
    c.phone.stuck = False
    out = daily.run(now=_utc(11, 10))
    assert [r["target"] for r in out["results"]] == ["584147654321"]
    assert len(c.phone.sent) == 2


def test_channel_target(fresh_db, monkeypatch):
    c = _client(dry_run=False, recipients="", channel_name="Tunotica", post_to_channel=True)
    _feed(monkeypatch)
    out = _mod("daily").run(now=_utc(11, 5))
    assert out["results"] == [{"target": "Tunotica", "status": "sent", "detail": out["results"][0]["detail"]}]


def test_interrupted_daily_submission_keeps_one_durable_claim(fresh_db, monkeypatch):
    client = _client(dry_run=False, recipients=PHONE)
    _feed(monkeypatch)
    original = _El.click
    class Interrupted(BaseException):
        pass
    def interrupt_after_tap(element):
        original(element)
        if element._name() == "send":
            raise Interrupted()
    monkeypatch.setattr(_El, "click", interrupt_after_tap)
    daily = _mod("daily")
    with pytest.raises(Interrupted):
        daily.run(now=_utc(11, 5))
    receipt, = _mod("models").recent()
    assert receipt["status"] == "sending" and receipt["app_version"] == client.phone.version
    assert daily.run(now=_utc(11, 10))["status"] == "done"
    assert len(client.phone.sent) == 1


def test_unreadable_composer_after_submission_is_uncertain(fresh_db, monkeypatch):
    client = _client(dry_run=False, recipients=PHONE)
    _feed(monkeypatch)
    original = _El.get_text
    def read(element):
        if element._name() == "entry" and client.phone.sent:
            raise OSError("Unreadable composer.")
        return original(element)
    monkeypatch.setattr(_El, "get_text", read)
    daily = _mod("daily")
    assert daily.run(now=_utc(11, 5))["results"][0]["status"] == "unverified"
    assert daily.run(now=_utc(11, 10))["status"] == "done"
    assert len(client.phone.sent) == 1


# --------------------------------------------------------------------------- routes
def test_routes(fresh_db, monkeypatch):
    c = _client()
    _feed(monkeypatch)
    http = c._flask_app.test_client()
    pv = http.get("/ext/devicekit-whatsapp/preview").get_json()
    assert pv["available"] is True and pv["text"] == TEXT and pv["chars"] == len(TEXT)
    st = http.get("/ext/devicekit-whatsapp/status").get_json()
    assert st["ready"] is True and st["device_id"] == DEV and st["schedule"]["recipients"] == 1
    r = http.post("/ext/devicekit-whatsapp/send", json={"to": PHONE})
    assert r.status_code == 200 and r.get_json()["dry_run"] is True
    c.phone.version = "2.27.0.1"
    r = http.post("/ext/devicekit-whatsapp/send", json={"to": PHONE, "text": "hola"})
    assert r.status_code == 409
    r = http.post("/ext/devicekit-whatsapp/send", json={"to": "123", "text": "hola"})
    assert r.status_code in (400, 409)
    sent = http.get("/ext/devicekit-whatsapp/sent").get_json()
    assert sent["count"] == 0
