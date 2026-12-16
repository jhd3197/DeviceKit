"""devicekit-cleaner: finds junk apps on a phone and removes the ones the user confirmed.

No phone and no adb here. ``Phone`` below is a pretend one that answers each of the cleaner's
commands in the format recorded from a Galaxy A03s (Android 13), and that really forgets or
switches off an app when told to. The apps on it are the ones a real carrier phone had installed by
itself. Any command it does not know fails the test, so a new one cannot slip in unnoticed.
"""
import base64
import json
import os
import re
import shutil
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import pytest
from flask import Flask, g

from devicekit.mixins.activity import ActivityMixin
from devicekit.mixins.automation import AutomationMixin
from devicekit.mixins.extensions import ExtensionsMixin, _EXTENSIONS_PKG_DIR
from devicekit.mixins.fleet_query import FleetQueryMixin
from devicekit.mixins.jobs import JobsMixin
from devicekit.mixins.notifications import NotificationsMixin

SLUG = "devicekit-cleaner"
PHONE = "R9TEST0001"
BASE = f"/ext/{SLUG}"
TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=TZ)
PLAY, GALAXY = "com.android.vending", "com.sec.android.app.samsungapps"
LAUNCHER, KEYBOARD = "com.sec.android.app.launcher", "com.samsung.android.honeyboard"


def stamp(when):
    return when.strftime("%Y-%m-%d %H:%M:%S")


class Phone:
    def __init__(self):
        self.apps, self.ran, self.shown = {}, [], []
        self.connected, self.silent, self.uninstall_says = True, None, None
        self.free_kb = 8_000_000
        self.log_start = NOW - timedelta(hours=24)
        self.record_start = NOW - timedelta(days=300)
        self.admins, self.accessibility, self.listeners = [], [], []
        self.add("com.android.settings", "Settings", system=True, used=1)
        self.add(LAUNCHER, system=True, icon=False)
        self.add(KEYBOARD, system=True, icon=False)
        self.add("com.android.systemui", system=True, icon=False)
        self.add(PLAY, "Play Store", system=True, used=1)
        self.add(GALAXY, "Galaxy Store", system=True, used=1)

    def add(self, package, name=None, installer=None, days=200, opened=True, used=None, system=False,
            icon=True, enabled=0, mb=50, path=None):
        """``days`` since it was installed, ``used`` = days since it was last open."""
        self.apps[package] = {
            "name": name, "installer": installer, "opened": opened, "system": system, "icon": icon,
            "enabled": enabled, "mb": mb, "used": used,
            "installed": "2008-12-31 16:00:00" if system else stamp(NOW - timedelta(days=days)),
            "path": path or (f"/system/app/{package}" if system else f"/data/app/~~x1==/{package}-y2==")}

    # ---- what the phone prints
    def _package(self, name, a):
        flags = "SYSTEM HAS_CODE ALLOW_CLEAR_USER_DATA" if a["system"] else "HAS_CODE ALLOW_CLEAR_USER_DATA"
        return (f"  Package [{name}] (f2770ff):\n    codePath={a['path']}\n    versionName=48.1.4\n"
                f"    flags=[ {flags} ]\n"
                f"    installerPackageName={a['installer'] or 'null'}\n"
                f"    User 0: ceDataInode=325815 installed=true hidden=false suspended=false "
                f"distractionFlags=0 stopped=true notLaunched={'false' if a['opened'] else 'true'} "
                f"enabled={a['enabled']} instant=false virtual=false\n"
                f"      firstInstallTime={a['installed']}\n    User 0:\n")

    def _usage(self):
        event = ('    time="{}" type={} package={}\n')
        out = ["user=0 \n", event.format(stamp(self.log_start), "STANDBY_BUCKET_CHANGED", "com.android.systemui")]
        out += [event.format(stamp(when), "ACTIVITY_RESUMED", p) for p, when in self.shown]
        out += [f'      package={p} totalTimeUsed="25:58" lastTimeUsed="{stamp(NOW - timedelta(days=a["used"]))}"\n'
                for p, a in self.apps.items() if a["used"] is not None]
        start = self.record_start
        return "".join(out) + f'      {int(start.timestamp() * 1000)}="{stamp(start)}"  size:3519byte\n'

    def _details(self):
        icons = "".join(f"  {p}/.Main\n" for p, a in self.apps.items()
                        if a["icon"] and a["enabled"] not in (2, 3))
        return (f"@@clock\n{int(NOW.timestamp())}\n+0800\n@@model\nGalaxy A03s\nSM-S134DL\n"
                f"@@space\n{self._df()}@@icons\n{len(self.apps)} activities found:\n{icons}"
                f"@@home\npriority=0 preferredOrder=0\n{LAUNCHER}/.activities.LauncherActivity\n"
                f"@@keyboard\n{KEYBOARD}/.service.HoneyBoardService\n"
                f"@@roles\n        name=android.app.role.HOME\n        holders={LAUNCHER}\n"
                f"@@accessibility\n{':'.join(p + '/.Service' for p in self.accessibility) or 'null'}\n"
                f"@@notifications\n{':'.join(p + '/.Listener' for p in self.listeners)}\n"
                "@@admins\n  Enabled Device Admins (User 0, provisioningState: 0):\n"
                + "".join(f"    {p}/.AdminReceiver:\n" for p in self.admins) + "  Constants:\n")

    def _df(self):
        return ("Filesystem       1K-blocks     Used Available Use% Mounted on\n"
                f"/dev/block/dm-45  23311344 14558920   {self.free_kb}  63% /data/user/0\n")

    def _sizes(self):
        known = {p: a for p, a in self.apps.items() if a["mb"] is not None}
        return (f"Package Names: {json.dumps(list(known))}\n"
                f"App Sizes: {json.dumps([a['mb'] * 10**6 for a in known.values()])}\n"
                f"App Data Sizes: {json.dumps([0] * len(known))}\n")

    def _read(self, command):
        from devicekit.extensions.devicekit_cleaner import phone as ask
        if command == ask.PACKAGES:
            return "".join(self._package(p, a) for p, a in self.apps.items())
        if command == ask.USAGE:
            return self._usage()
        if command == ask.DETAILS:
            return self._details()
        if command == ask.SIZES:
            return self._sizes()
        if command == ask.FREE_SPACE:
            return self._df()
        if command == ask.MODEL:
            return "Galaxy A03s\nSM-S134DL\n"
        if command == ask.names(LAUNCHER):
            return "".join(f"}} targetComponent=ComponentInfo{{{p}/.Main}} screen=1 title={a['name']} hidden=0\n"
                           for p, a in self.apps.items() if a["name"])
        for package, a in self.apps.items():
            if command == ask.one_package(package):
                return self._package(package, a)
        if command.startswith("dumpsys package "):
            return ""
        if command.startswith("du -sk /data/app/"):
            return "".join(f"1024\t{p}\n" for p in command.split()[2:])
        raise AssertionError(f"The cleaner asked the phone something new: {command}")

    # ---- adb
    def adb(self, args, device):
        assert device == PHONE
        text = args if isinstance(args, str) else " ".join(args)
        asked = re.fullmatch(r"shell \((.*); echo; echo __dk_end__\) 2>/dev/null \| base64", text, re.S)
        if asked:
            if self.silent and self.silent in asked[1]:
                return ""                                # what the host returns when adb fails
            out = self._read(asked[1]) + "\n__dk_end__\n"
            return base64.encodebytes(out.encode()).decode().replace("\n", "\r\n")
        self.ran.append(text)
        m = re.fullmatch(r"(uninstall|shell pm disable-user --user 0|shell pm enable --user 0) (\S+)", text)
        assert m, f"The cleaner ran something new: {text}"
        if m[1] == "uninstall":
            if self.uninstall_says:
                return self.uninstall_says
            assert not self.apps[m[2]]["system"], "a preinstalled app cannot be uninstalled"
            self.free_kb += (self.apps.pop(m[2])["mb"] or 1) * 1000
            return "Success"
        self.apps[m[2]]["enabled"] = 3 if "disable-user" in m[1] else 1
        return f"Package {m[2]} new state: {'disabled-user' if 'disable' in m[1] else 'enabled'}"


class _Host(ExtensionsMixin, AutomationMixin, FleetQueryMixin, JobsMixin, NotificationsMixin, ActivityMixin):
    def __init__(self, phone):
        self.phone, self._activities, self.notified, self.screen = phone, [], [], []

    def broadcast(self, *a, **k):
        pass

    def get_connected_devices(self):
        return [PHONE] if self.phone.connected else []

    def run_adb_command(self, args, device=None):
        return self.phone.adb(args, device)

    def notify_event(self, event_key, **kwargs):
        self.notified.append((event_key, kwargs))
        return super().notify_event(event_key, **kwargs)


@pytest.fixture(autouse=True)
def _clean_up():
    from devicekit.jobs import registry
    before = set(os.listdir(_EXTENSIONS_PKG_DIR)) if os.path.isdir(_EXTENSIONS_PKG_DIR) else set()
    yield
    after = set(os.listdir(_EXTENSIONS_PKG_DIR)) if os.path.isdir(_EXTENSIONS_PKG_DIR) else set()
    for name in after - before:
        if name != "__init__.py":
            shutil.rmtree(os.path.join(_EXTENSIONS_PKG_DIR, name), ignore_errors=True)
    AutomationMixin._ext_step_types.clear()
    registry.clear()


@pytest.fixture
def phone():
    return Phone()


@pytest.fixture
def host(fresh_db, phone, monkeypatch):
    import devicekit_sdk

    client = _Host(phone)
    control = devicekit_sdk.device_control

    def counted(slug, device_id):
        client.screen.append(device_id)
        return control(slug, device_id)

    # ``device_control`` is where DeviceKit makes a command wait for the phone's screen. The lock
    # itself needs a real connection, so it is left out here; what matters is who goes through it.
    monkeypatch.setattr(devicekit_sdk, "device_control", counted)
    monkeypatch.setattr(devicekit_sdk, "external_screen", lambda *_: nullcontext(), raising=False)
    client.init_extensions()
    client._flask_app = Flask(__name__)
    assert client.install_builtin_extension(SLUG)["status"] == "active"
    return client


@pytest.fixture
def web(host):
    return host._flask_app.test_client()


def scan(web):
    r = web.get(f"{BASE}/devices/{PHONE}/scan")
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def offered(data):
    """``{package: (group key, card)}``"""
    return {a["package"]: (g_["key"], a) for g_ in data["groups"] for a in g_["apps"]}


def clean(web, *packages):
    return web.post(f"{BASE}/devices/{PHONE}/clean", json={"packages": list(packages)})


def history(web):
    return web.get(f"{BASE}/devices/{PHONE}/history").get_json()["history"]


def parser():
    from devicekit.extensions.devicekit_cleaner import parse
    return parse


# ------------------------------------------------------------------- install
def test_installs_with_its_page_tab_tables_and_weekly_job(host, web):
    from sqlalchemy import inspect
    from devicekit.db import get_engine
    from devicekit.notifications import catalog

    assert web.get(f"{BASE}/ping").get_json()["ok"] is True
    env = host.get_contributions_envelope()
    assert {r["path"]: r["component"] for r in env["routes"]}["/x/cleaner"] == "CleanerPage"
    assert [w["component"] for w in env["widgets"] if w["slot"] == "node-detail.tabs"] == ["CleanerTab"]
    assert {"ext_devicekit_cleaner_history", "ext_devicekit_cleaner_keep",
            "ext_devicekit_cleaner_checks"} <= set(inspect(get_engine()).get_table_names())
    assert [s["kind"] for s in host.list_scheduled_jobs(owner_type="extension", owner_id=SLUG)] \
        == ["devicekit_cleaner.weekly"]
    assert catalog.get("cleaner.self_installed")
    assert not host.get_extension_config_raw(SLUG).get("weekly_check")


# ------------------------------------------------------------------- parsing
def test_parses_packages_as_the_phone_prints_them(host):
    text = """\
  Package [com.zhiliaoapp.musically] (f2770ff):
    codePath=/data/app/~~HYvMMnZ2B7VeFzugHPqUCg==/com.zhiliaoapp.musically-i6YfuZx6P-2mzmaSw-6JvA==
    versionName=48.1.4
    flags=[ HAS_CODE ALLOW_CLEAR_USER_DATA ALLOW_BACKUP KILL_AFTER_RESTORE LARGE_HEAP ]
    installerPackageName=com.android.vending
    User 0: ceDataInode=325815 installed=true hidden=false stopped=true notLaunched=true enabled=0 instant=false
      firstInstallTime=2026-12-16 04:39:51
    User 0:
  Package [com.samsung.android.calendar] (26e244f):
    codePath=/data/app/~~8xZeXfRJ9aesA_X_8cPUPw==/com.samsung.android.calendar-dsJHEnbhdnAWxZIJGmrzNQ==
    flags=[ SYSTEM HAS_CODE ALLOW_CLEAR_USER_DATA UPDATED_SYSTEM_APP ]
    installerPackageName=null
    User 0: ceDataInode=2 installed=true hidden=false stopped=false notLaunched=false enabled=4 instant=false
      firstInstallTime=2008-12-31 16:00:00
  Package [com.android.settings.en] (1007c53):
    codePath=/data/overlays/current_locale_apks/files/com.android.settings.en.apk
    flags=[ ALLOW_CLEAR_USER_DATA ALLOW_BACKUP ]
    User 0: ceDataInode=0 installed=true hidden=false stopped=false notLaunched=false enabled=1 instant=false
  Package [com.example.gone] (1):
    codePath=/data/app/x
    User 0: ceDataInode=0 installed=false hidden=false stopped=true notLaunched=true enabled=0
Hidden system packages:
  Package [com.samsung.android.calendar] (81dd566):
    codePath=/system/app/SamsungCalendar
    flags=[ SYSTEM HAS_CODE ]
    User 0: ceDataInode=2 installed=true hidden=false stopped=false notLaunched=true enabled=2
"""
    apps = parser().packages(text, TZ)
    assert list(apps) == ["com.zhiliaoapp.musically", "com.samsung.android.calendar", "com.android.settings.en"]
    tiktok, calendar, pack = apps.values()
    assert (tiktok["installer"], tiktok["opened"], tiktok["preinstalled"]) == (PLAY, False, False)
    assert tiktok["first_install"] == datetime(2026, 12, 16, 4, 39, 51, tzinfo=TZ).timestamp()
    # Updated preinstalled app: the copy in /data counts, not the hidden factory one.
    assert calendar["preinstalled"] and calendar["opened"] and calendar["state"] == "asleep"
    assert calendar["first_install"] is None and calendar["installer"] is None
    assert pack["preinstalled"], "a language pack is part of the phone though it is not flagged SYSTEM"


@pytest.mark.parametrize("code,state", [(0, "on"), (1, "on"), (2, "off"), (3, "off"), (4, "asleep")])
def test_reads_whether_an_app_is_on(host, phone, code, state):
    phone.add("com.x.y", enabled=code)
    text = phone._package("com.x.y", phone.apps["com.x.y"])
    assert parser().packages(text, TZ)["com.x.y"]["state"] == state


def test_parses_usage_with_the_start_of_each_record(host):
    text = """\
user=0
  Last 24 hour events (timeRange="12/15/2026, 5:07 AM \u2013 12/16/2026, 5:07 AM" )
    time="2026-12-15 05:20:16" type=STANDBY_BUCKET_CHANGED package=com.sec.android.app.camera standbyBucket=10
    time="2026-12-16 05:07:04" type=ACTIVITY_RESUMED package=com.instagram.barcelona
      package=com.android.systemui totalTimeUsed="25:58" lastTimeUsed="2026-12-14 12:34:40"
      package=com.android.systemui totalTimeUsed="00:02" lastTimeUsed="2026-04-30 11:20:31"
      package=com.never.opened totalTimeUsed="00:00" lastTimeUsed="1970-01-01 08:00:00"
      1782602882743="2026-06-28 07:28:02"  size:3519byte
      1797091677178="2026-12-13 00:07:57"  size:31721byte
"""
    use = parser().usage(text, TZ)

    def at(*when):
        return datetime(*when, tzinfo=TZ).timestamp()

    assert use["last"] == {"com.instagram.barcelona": at(2026, 12, 16, 5, 7, 4),
                           "com.android.systemui": at(2026, 12, 14, 12, 34, 40)}
    assert use["shown"] == {"com.instagram.barcelona": [at(2026, 12, 16, 5, 7, 4)]}
    assert use["events_since"] == at(2026, 12, 15, 5, 20, 16)
    assert use["since"] == 1782602882.743


def test_small_parsers(host):
    p = parser()
    assert p.sizes('Package Names: ["a.b","c.d"]\nApp Sizes: [10,20]\nApp Data Sizes: [1,2]\n') == {"a.b": 11, "c.d": 22}
    assert p.sizes('Package Names: ["a.b","c.d"]\nApp Sizes: [10]\nApp Data Sizes: [1,2]\n') == {}
    assert p.space("Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/block/dm-45  200 150 50  75% /data\n") \
        == {"total": 200 * 1024, "free": 50 * 1024}
    assert p.components("com.a.b/.Svc:com.c.d/com.c.d.Svc\nnull") == ["com.a.b", "com.c.d"]
    assert p.admins("  Enabled Device Admins (User 0, provisioningState: 0):\n    com.a.b/.Admin:\n  Constants:\n"
                    "    com.not.admin/.X:\n") == ["com.a.b"]
    assert p.roles("  name=android.app.role.BROWSER\n  holders=com.a.b\n  name=android.app.role.SMS\n") \
        == {"BROWSER": ["com.a.b"]}
    assert p.names("} targetComponent=ComponentInfo{com.t.mysites/com.t.Main} screen=1 cell(0,4) "
                   "user=UserHandle{0} title=MySites hidden=0 screenType=0") == {"com.t.mysites": "MySites"}
    assert p.model("Galaxy A03s\nSM-S134DL\n") == "Galaxy A03s (SM-S134DL)"
    assert p.model("null\nSM-S134DL\n") == "SM-S134DL"
    assert p.guess_name("com.acme.photo_editor.free") == "Photo Editor"


# ------------------------------------------------------------------ grouping
def test_groups_each_app_once_with_a_reason(web, phone):
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, days=40, opened=False, mb=506)
    phone.add("com.dti.tracfone", system=True, icon=False, mb=900)
    phone.add("com.samsung.android.calendar", "Calendar", PLAY, days=50, opened=False, system=True)
    phone.apps["com.samsung.android.calendar"]["installed"] = stamp(NOW - timedelta(days=50))
    phone.add("com.handmark.expressweather", "1Weather", PLAY, days=300, used=200)
    phone.add("tech.ula", "UserLAnd", days=300, used=200)
    phone.add("com.instagram.android", "Instagram", PLAY, days=100, used=1)
    phone.add("com.android.settings.en", icon=False, path="/data/overlays/current_locale_apks/files/x.apk")
    data = scan(web)
    got = offered(data)
    assert {p: key for p, (key, _) in got.items()} == {
        "com.nebula.mahjongtile": "self_installed", "com.dti.tracfone": "ad_apps",
        "com.samsung.android.calendar": "never_opened", "com.handmark.expressweather": "unused",
        "tech.ula": "worth_a_look"}
    assert all(card["reasons"] for _, card in got.values())
    # Only the first two groups may arrive ticked.
    assert {p for p, (_, card) in got.items() if card["preselect"]} == {"com.nebula.mahjongtile", "com.dti.tracfone"}
    assert {p: card["action"] for p, (_, card) in got.items()} == {
        "com.nebula.mahjongtile": "uninstall", "com.dti.tracfone": "switch_off",
        "com.samsung.android.calendar": "switch_off", "com.handmark.expressweather": "uninstall",
        "tech.ula": "uninstall"}
    mahjong = got["com.nebula.mahjongtile"][1]
    assert (mahjong["name"], mahjong["size_bytes"]) == ("Mahjong Blast", 506 * 10**6)
    assert mahjong["reasons"] == ["Came from the Galaxy Store on 6 Nov 2026. Never opened."]
    assert data["model"] == "Galaxy A03s (SM-S134DL)" and data["free_bytes"] == 8_000_000 * 1024


@pytest.mark.parametrize("store_shown,log_hours,group,ticked", [
    (-10, 24, "never_opened", False),     # store on screen 10 minutes before: someone chose it
    (None, 24, "self_installed", True),   # the log covers that moment and the store was closed
    (None, 1, "self_installed", False),   # nobody knows any more: listed, but not ticked
])
def test_an_app_picked_by_hand_is_not_called_self_installed(web, phone, store_shown, log_hours, group, ticked):
    phone.add("com.zhiliaoapp.musically", "TikTok", PLAY, days=0.1, opened=False)
    phone.log_start = NOW - timedelta(hours=log_hours)
    if store_shown is not None:
        phone.shown.append((PLAY, NOW - timedelta(days=0.1) + timedelta(minutes=store_shown)))
    key, card = offered(scan(web))["com.zhiliaoapp.musically"]
    assert (key, card["preselect"]) == (group, ticked)


@pytest.mark.parametrize("where", ["admins", "accessibility", "listeners"])
def test_special_access_is_worth_a_look_and_never_ticked(web, phone, where):
    phone.add("com.odd.helper", "Helper", PLAY, days=5, opened=False)
    getattr(phone, where).append("com.odd.helper")
    key, card = offered(scan(web))["com.odd.helper"]
    assert key == "worth_a_look" and not card["preselect"] and len(card["reasons"]) == 2


def test_unused_days_is_a_setting(host, web, phone):
    phone.add("com.some.app", "Some", PLAY, days=100, used=40)
    assert "com.some.app" not in offered(scan(web))
    host.update_extension_config(SLUG, {"unused_days": 30})
    assert offered(scan(web))["com.some.app"][0] == "unused"


def test_the_ad_app_list_matches_by_prefix(host):
    from devicekit.extensions.devicekit_cleaner import rules
    for package in ("com.dti.tracfone", "com.dti.att", "com.digitalturbine.toolbar", "com.aura.oobe.samsung",
                    "com.ironsource.appcloud.oobe"):
        assert rules.ad_app(package), package
    for package in ("com.dtix.app", "org.com.dti.app", "com.facebook.katana", "com.samsung.android.app.notes"):
        assert not rules.ad_app(package), package


def test_the_scan_only_reads_and_leaves_the_screen_alone(host, web, phone):
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False)
    scan(web)
    assert phone.ran == [] and host.screen == []


def test_a_new_app_without_a_size_is_measured(web, phone):
    phone.add("car.jam.traffic.seat.unblock", "Car Jam", GALAXY, days=1, opened=False, mb=None)
    assert offered(scan(web))["car.jam.traffic.seat.unblock"][1]["size_bytes"] == 1024 * 1024


# ---------------------------------------------------------------- protection
PROTECTED = ["com.devicekit.agent", "org.devicekit.reader", "com.github.uiautomator", "com.github.uiautomator.test",
             "com.android.adbkeyboard", LAUNCHER, KEYBOARD, "com.android.settings", "com.android.systemui", PLAY,
             "com.google.android.gms"]


@pytest.mark.parametrize("package", PROTECTED)
def test_the_api_refuses_protected_apps(web, phone, package):
    # As tempting as it gets: user-installed, from a store, never opened.
    phone.add(package, "Tempting", GALAXY, days=5, opened=False)
    data = scan(web)
    assert package not in offered(data) and package in {p["package"] for p in data["protected"]}
    r = clean(web, package)
    assert r.status_code == 409 and r.get_json()["refused"][0]["package"] == package
    assert phone.ran == [] and history(web) == []


def test_one_protected_app_stops_the_whole_list(web, phone):
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False)
    phone.add("com.devicekit.agent", "DeviceKit Agent")
    r = clean(web, "com.nebula.mahjongtile", "com.devicekit.agent")
    assert r.status_code == 409 and [a["name"] for a in r.get_json()["refused"]] == ["DeviceKit Agent"]
    assert phone.ran == [] and "com.nebula.mahjongtile" in phone.apps


def test_protects_the_app_an_active_extension_drives(host, web, phone):
    phone.add("com.expressvpn.vpn", "ExpressVPN", PLAY, days=200, used=150)
    phone.add("com.android.chrome", "Chrome", PLAY, days=200, used=150)
    assert {"com.expressvpn.vpn", "com.android.chrome"} <= set(offered(scan(web)))
    host.install_builtin_extension("devicekit-vpn")
    host.install_builtin_extension("devicekit-browser")
    reasons = {p["package"]: p["reason"] for p in scan(web)["protected"]}
    assert "ExpressVPN" in reasons["com.expressvpn.vpn"] and "com.android.chrome" in reasons
    assert clean(web, "com.expressvpn.vpn").status_code == 409
    host.disable_extension("devicekit-vpn")
    assert "com.expressvpn.vpn" in offered(scan(web))


def test_protects_the_app_a_saved_automation_opens(host, web, phone):
    phone.add("com.some.app", "Some", PLAY, days=200, used=150)
    host.list_automations = lambda: [{"name": "Morning", "steps": [{"config": {"package": "com.some.app"}}]}]
    assert {p["package"]: p["reason"] for p in scan(web)["protected"]}["com.some.app"] \
        == "DeviceKit uses it: the automation Morning"


def test_refuses_what_the_scan_did_not_suggest(web, phone):
    phone.add("com.instagram.android", "Instagram", PLAY, days=100, used=1)
    phone.add("com.dti.tracfone", system=True, icon=False, enabled=3)
    reasons = [clean(web, p).get_json()["refused"][0]["reason"]
               for p in ("com.instagram.android", "com.dti.tracfone", "com.not.here")]
    assert reasons == ["The cleaner did not suggest removing it", "It is already switched off",
                       "It is not on this phone"]
    assert phone.ran == []


@pytest.mark.parametrize("body", [None, [], {}, {"packages": []}, {"packages": "com.a.b"}, {"packages": [7]},
                                  {"packages": ["com.a.b; rm -rf /sdcard"]}, {"packages": ["com.a.b"] * 101}])
def test_rejects_a_malformed_list(web, phone, body):
    assert web.post(f"{BASE}/devices/{PHONE}/clean", json=body).status_code == 400
    assert phone.ran == []


def test_the_user_can_keep_an_app_and_change_their_mind(web, phone):
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False)
    r = web.post(f"{BASE}/keep", json={"package": "com.nebula.mahjongtile", "name": "Mahjong Blast"})
    assert [k["package"] for k in r.get_json()["keep"]] == ["com.nebula.mahjongtile"]
    data = scan(web)
    assert offered(data) == {}
    assert [p["package"] for p in data["protected"] if p["kept_by_user"]] == ["com.nebula.mahjongtile"]
    assert clean(web, "com.nebula.mahjongtile").status_code == 409
    assert web.delete(f"{BASE}/keep/com.nebula.mahjongtile").get_json()["count"] == 0
    assert "com.nebula.mahjongtile" in offered(scan(web))
    assert web.post(f"{BASE}/keep", json={"package": "not an app"}).status_code == 400


# ------------------------------------------------------------------ cleaning
def test_uninstalls_user_apps_and_switches_off_preinstalled_ones(host, web, phone):
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False, mb=506)
    phone.add("com.dti.tracfone", system=True, icon=False)
    r = clean(web, "com.nebula.mahjongtile", "com.dti.tracfone", "com.nebula.mahjongtile").get_json()
    assert phone.ran == ["uninstall com.nebula.mahjongtile", "shell pm disable-user --user 0 com.dti.tracfone"]
    assert [(a["package"], a["action"], a["status"]) for a in r["results"]] == [
        ("com.nebula.mahjongtile", "uninstall", "done"), ("com.dti.tracfone", "switch_off", "done")]
    assert r["freed_bytes"] == 506_000 * 1024
    assert "com.nebula.mahjongtile" not in phone.apps and phone.apps["com.dti.tracfone"]["enabled"] == 3
    assert host.screen == [PHONE, PHONE], "each change goes through DeviceKit's screen lock"
    assert {(a["action"], a["details"]["package"]) for a in host._activities} >= {
        ("cleaner_uninstall", "com.nebula.mahjongtile"), ("cleaner_switch_off", "com.dti.tracfone")}

    rows = {h["package"]: h for h in history(web)}
    assert rows["com.nebula.mahjongtile"]["store_url"] == \
        "https://galaxystore.samsung.com/detail/com.nebula.mahjongtile"
    assert not rows["com.nebula.mahjongtile"]["can_undo"] and rows["com.dti.tracfone"]["can_undo"]
    assert offered(scan(web))["com.dti.tracfone"][1]["selectable"] is False


def test_says_so_when_the_phone_refuses_and_goes_on_with_the_rest(web, phone):
    phone.add("com.odd.helper", "Helper", PLAY, days=5)
    phone.admins.append("com.odd.helper")
    phone.add("com.dti.tracfone", system=True, icon=False)
    phone.uninstall_says = "Failure [DELETE_FAILED_DEVICE_POLICY_MANAGER]"
    helper, ad = clean(web, "com.odd.helper", "com.dti.tracfone").get_json()["results"]
    assert helper["status"] == "failed" and "administers the phone" in helper["detail"]
    assert ad["status"] == "done"
    assert {h["package"]: h["status"] for h in history(web)} == {"com.odd.helper": "failed", "com.dti.tracfone": "done"}


def test_success_is_what_the_phone_shows_not_what_adb_says(web, phone):
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False)
    phone.uninstall_says = "Success"          # but the app is still there
    assert clean(web, "com.nebula.mahjongtile").get_json()["results"][0]["status"] == "failed"


def test_no_answer_is_never_read_as_gone(web, phone):
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False)
    phone.silent = "dumpsys package com.nebula.mahjongtile"
    r = clean(web, "com.nebula.mahjongtile").get_json()["results"][0]
    assert r["status"] == "unconfirmed" and "stopped answering" in r["detail"]


def test_a_busy_screen_is_reported_and_nothing_changes(web, phone, monkeypatch):
    import devicekit_sdk

    class Busy:
        def uninstall_app(self, _package):
            raise RuntimeError("The phone screen is reserved.")

    monkeypatch.setattr(devicekit_sdk, "device_control", lambda *_: Busy())
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False)
    r = clean(web, "com.nebula.mahjongtile").get_json()["results"][0]
    assert (r["status"], r["detail"]) == ("failed", "The phone screen is reserved.")
    assert "com.nebula.mahjongtile" in phone.apps


def test_a_phone_that_is_gone_or_silent(web, phone):
    phone.silent = "dumpsys package packages"
    assert web.get(f"{BASE}/devices/{PHONE}/scan").status_code == 502
    phone.connected = False
    assert web.get(f"{BASE}/devices/{PHONE}/scan").status_code == 404
    assert clean(web, "com.a.b").status_code == 404
    assert web.get(f"{BASE}/devices").get_json() == {"devices": [], "count": 0}


def test_lists_connected_phones_by_name(web):
    assert web.get(f"{BASE}/devices").get_json()["devices"] == [
        {"device_id": PHONE, "name": "Galaxy A03s (SM-S134DL)"}]


# ---------------------------------------------------------------------- undo
def undo(web, row, device=PHONE):
    return web.post(f"{BASE}/devices/{device}/history/{row}/undo")


def test_undo_switches_the_app_back_on(host, web, phone):
    phone.add("com.dti.tracfone", system=True, icon=False)
    row = clean(web, "com.dti.tracfone").get_json()["results"][0]["id"]
    r = undo(web, row)
    assert r.status_code == 200 and phone.apps["com.dti.tracfone"]["enabled"] == 1
    assert phone.ran[-1] == "shell pm enable --user 0 com.dti.tracfone"
    entry = history(web)[0]
    assert entry["undone_at"] and not entry["can_undo"]
    assert "cleaner_undo" in {a["action"] for a in host._activities}
    assert undo(web, row).status_code == 400, "only once"
    assert offered(scan(web))["com.dti.tracfone"][1]["selectable"] is True


def test_undo_is_only_for_switched_off_apps_of_this_phone(web, phone):
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False)
    row = clean(web, "com.nebula.mahjongtile").get_json()["results"][0]["id"]
    ran = list(phone.ran)
    assert undo(web, row).status_code == 400
    assert undo(web, row, "another-phone").status_code == 404
    assert undo(web, "nope").status_code == 404
    assert phone.ran == ran


def test_a_change_cut_short_by_a_crash_can_still_be_undone(web, phone):
    from devicekit.extensions.devicekit_cleaner import models
    phone.add("com.dti.tracfone", system=True, icon=False, enabled=3)
    row = models.start(PHONE, {"package": "com.dti.tracfone", "name": "Ad app", "installer": None, "size": 1},
                       "switch_off")
    assert history(web)[0]["status"] == "started" and history(web)[0]["can_undo"]
    assert undo(web, row).status_code == 200 and phone.apps["com.dti.tracfone"]["enabled"] == 1


# -------------------------------------------------------------- weekly check
def test_the_weekly_check_is_off_by_default_and_only_notifies(host, web, phone, monkeypatch):
    from devicekit.extensions.devicekit_cleaner import models, weekly
    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False)
    assert "skipped" in weekly.tick() and models.last_check(PHONE) is None

    host.update_extension_config(SLUG, {"weekly_check": True})
    assert weekly.tick() == {"checked": {PHONE: []}}, "the first look only learns what is there"
    phone.add("com.puzzlegames.puzzlebrickslegend", "Color Block", GALAXY, days=2, opened=False)
    assert weekly.tick() == {"checked": {}}, "not again within the week"

    later = weekly.time.time() + 7 * 86400
    monkeypatch.setattr(weekly.time, "time", lambda: later)
    assert weekly.tick() == {"checked": {PHONE: ["Color Block"]}}
    (event, sent), = host.notified
    assert event == "cleaner.self_installed" and "Color Block" in str(sent) and "Mahjong" not in str(sent)
    assert phone.ran == [] and "com.puzzlegames.puzzlebrickslegend" in phone.apps


# -------------------------------------------------------------------- access
def test_a_read_only_key_can_scan_but_not_remove(host, web, phone):
    class Key:
        scopes, full_access = ["devices:read"], False

    phone.add("com.nebula.mahjongtile", "Mahjong Blast", GALAXY, opened=False)
    scan(web)
    host._flask_app.before_request_funcs.setdefault(None, []).append(lambda: setattr(g, "principal", Key()))
    scan(web)
    assert clean(web, "com.nebula.mahjongtile").status_code == 403
    assert undo(web, "x").status_code == 403
    assert web.post(f"{BASE}/keep", json={"package": "com.a.b"}).status_code == 403
    assert web.delete(f"{BASE}/keep/com.a.b").status_code == 403
    assert phone.ran == []


def test_cleaning_is_rate_limited(host, web):
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address
    Limiter(get_remote_address, app=host._flask_app, default_limits=["200 per minute"], storage_uri="memory://")
    assert [clean(web, "com.not.here").status_code for _ in range(6)] == [409] * 5 + [429]
