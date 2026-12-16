"""Scan a phone, remove what the user confirmed, and undo.

``clean`` never trusts the page. It scans again, and refuses the whole list, before touching
anything, if one app on it is protected or is not something the scan suggested.
"""
import json
import re
import threading
import time
from contextlib import contextmanager

import devicekit_sdk

from . import models, parse, phone, rules

SLUG = "devicekit-cleaner"
log = devicekit_sdk.logger(SLUG)

_busy = set()
_lock = threading.Lock()


class NotConnected(LookupError):
    pass


class Busy(RuntimeError):
    pass


class Refused(ValueError):
    """Nothing was touched. ``apps`` lists ``{package, name, reason}``."""

    def __init__(self, apps):
        super().__init__("Nothing was removed. " + " ".join(
            f"{a['name']}: {a['reason']}." for a in apps))
        self.apps = apps


# -------------------------------------------------------------------- scanning
def devices():
    """The phones adb can reach now, with a name a person recognises."""
    out = []
    for device_id in phone.connected():
        try:
            name = parse.model(phone.read(device_id, phone.MODEL))
        except phone.PhoneError:
            name = ""
        out.append({"device_id": device_id, "name": name or device_id})
    return out


def _host_apps():
    """``{package: who uses it}``: apps that active extensions and saved automations drive."""
    host, out = devicekit_sdk.get_host(), {}
    for ext in host.list_extensions():
        if ext.get("status") != "active":
            continue
        name = ext.get("display_name") or ext["slug"]
        declared = (ext.get("manifest", {}).get("device_requirements") or {}).get("package")
        # App drivers let the user point them at another package in their settings.
        for package in (declared, (ext.get("config") or {}).get("package"),
                        *rules.KNOWN["driven"].get(ext["slug"], ())):
            if package:
                out.setdefault(package, name)
    for automation in (host.list_automations() if hasattr(host, "list_automations") else ()):
        for package in re.findall(r'"([A-Za-z]\w*(?:\.\w+)+)"', json.dumps(automation)):
            out.setdefault(package, f"the automation {automation.get('name')}")
    return out


def snapshot(device_id):
    """Read the phone once. Everything after this is a decision over plain data."""
    if device_id not in phone.connected():
        raise NotConnected("This phone is not connected over USB or Wi-Fi debugging.")
    d = parse.sections(phone.read(device_id, phone.DETAILS))
    clock = (d.get("clock") or "").split()
    tz = parse.zone(clock[1] if len(clock) > 1 else "")
    apps = parse.packages(phone.read(device_id, phone.PACKAGES), tz)
    if not apps:
        raise phone.PhoneError("The phone did not list its apps. Try again.")
    roles = parse.roles(d.get("roles"))
    home = parse.components(d.get("home")) + roles.get("HOME", [])
    names = {}
    for launcher in home[:1]:
        names = parse.names(phone.read(device_id, phone.names(launcher)))
    try:
        unused_days = max(int(devicekit_sdk.config(SLUG).get("unused_days") or 90), 7)
    except (TypeError, ValueError):
        unused_days = 90
    snap = {
        "device_id": device_id,
        "model": parse.model(d.get("model")) or device_id,
        "now": float(clock[0]) if clock and clock[0].isdigit() else time.time(),
        "tz": tz,
        "space": parse.space(d.get("space") or ""),
        "apps": apps,
        "icons": set(parse.components(d.get("icons"))),
        "home": set(home),
        "keyboard": set(parse.components(d.get("keyboard"))),
        "defaults": {p for holders in roles.values() for p in holders},
        "accessibility": set(parse.components(d.get("accessibility"))),
        "notifications": set(parse.components(d.get("notifications"))),
        "admins": set(parse.admins(d.get("admins"))),
        "usage": parse.usage(phone.read(device_id, phone.USAGE), tz),
        "driven": _host_apps(),
        "keep": {k["package"] for k in models.kept()},
        "unused_days": unused_days,
    }
    sizes = parse.sizes(phone.read(device_id, phone.SIZES))
    for package, app in apps.items():
        app["size"] = sizes.get(package)
        ad = rules.ad_app(package)
        app["name"] = (names.get(package) or (f"{ad['maker']} app" if ad else None)
                       or parse.guess_name(package))
    return snap


def judge(snap):
    """``(offered, protected)``: what the user may act on, and what is refused with the reason."""
    offered, protected = {}, {}
    for package, app in snap["apps"].items():
        why = rules.protection(app, snap)
        if why:
            protected[package] = why
            continue
        verdict = rules.classify(app, snap)
        if verdict:
            offered[package] = verdict
    return offered, protected


def _measure(snap, packages):
    """Sizes for the apps the phone's own daily count does not know yet."""
    paths = {a["path"]: a for a in (snap["apps"][p] for p in packages)
             if a["size"] is None and re.fullmatch(r"/[\w./~=+-]+", a["path"] or "")}
    if paths:
        found = parse.folder_sizes(phone.read(snap["device_id"], phone.folder_sizes(paths)))
        for path, size in found.items():
            if path in paths:
                paths[path]["size"] = size


def scan(device_id):
    """The page's data: apps by group, with reasons, plus what is protected."""
    snap = snapshot(device_id)
    offered, protected = judge(snap)
    _measure(snap, offered)
    last = snap["usage"]["last"]

    def card(package, verdict):
        app = snap["apps"][package]
        return {
            "package": package, "name": app["name"], "version": app["version"],
            "reasons": verdict["reasons"], "preselect": verdict["preselect"],
            "selectable": app["state"] != "off", "state": app["state"],
            "action": "switch_off" if app["preinstalled"] else "uninstall",
            "size_bytes": app["size"], "installed_at": app["first_install"],
            "last_used_at": last.get(package),
            "store_url": rules.store_page(package, app["installer"]),
        }

    groups = []
    for key, title, about in rules.GROUPS:
        cards = [card(p, v) for p, v in offered.items() if v["group"] == key]
        cards.sort(key=lambda c: (not c["selectable"], -(c["size_bytes"] or 0), c["name"].lower()))
        groups.append({"key": key, "title": title,
                       "about": about.format(days=snap["unused_days"]), "apps": cards})
    visible = [p for p in protected
               if p in snap["icons"] or p in snap["keep"] or not snap["apps"][p]["preinstalled"]]
    return {
        "device_id": device_id, "model": snap["model"], "scanned_at": time.time(),
        "free_bytes": snap["space"]["free"], "total_bytes": snap["space"]["total"],
        "app_count": len(snap["apps"]), "unused_days": snap["unused_days"],
        "record_since": snap["usage"]["since"], "groups": groups,
        "protected": sorted(
            ({"package": p, "name": snap["apps"][p]["name"], "reason": protected[p],
              "kept_by_user": protected[p] == rules.KEPT} for p in visible),
            key=lambda a: a["name"].lower()),
        "system_count": len(protected) - len(visible),
    }


# -------------------------------------------------------------------- cleaning
@contextmanager
def _one_at_a_time(device_id):
    with _lock:
        if device_id in _busy:
            raise Busy("The cleaner is already working on this phone.")
        _busy.add(device_id)
    try:
        yield
    finally:
        with _lock:
            _busy.discard(device_id)


def _state(device_id, package):
    """``gone``, ``on``, ``asleep`` or ``off``, read from the phone now."""
    text = phone.read(device_id, phone.one_package(package))
    app = parse.packages(text, parse.zone("")).get(package)
    return app["state"] if app else "gone"


def _activity(action, device_id, details):
    host = devicekit_sdk.get_host()
    if hasattr(host, "log_activity"):
        host.log_activity(action, device_id, details)


_FAILURES = {
    "DEVICE_POLICY_MANAGER": "It administers the phone. Take that access away in the phone's "
                             "settings, then try again.",
    "OWNER_BLOCKED": "The phone's owner settings block removing it.",
    "USER_RESTRICTED": "The phone's settings block removing apps.",
}


def _explain(output):
    for code, text in _FAILURES.items():
        if code in output:
            return text
    return output or "The phone gave no reason."


def _apply(device_id, package, change, wanted):
    """Run one change, then look at the phone to see if it took. ``(status, detail)``."""
    try:
        output = change(device_id, package)
    except Exception as e:  # noqa: BLE001 - a busy screen must not stop the rest of the list
        return "failed", str(e)
    try:
        state = _state(device_id, package)
    except phone.PhoneError as e:
        return "unconfirmed", str(e)
    return ("done", "") if state in wanted else ("failed", _explain(output))


def clean(device_id, packages):
    packages = list(dict.fromkeys(packages))
    with _one_at_a_time(device_id):
        snap = snapshot(device_id)
        offered, protected = judge(snap)
        refused = []
        for package in packages:
            app = snap["apps"].get(package)
            reason = ("It is not on this phone" if app is None
                      else protected.get(package)
                      or ("The cleaner did not suggest removing it" if package not in offered
                          else "It is already switched off" if app["state"] == "off" else None))
            if reason:
                refused.append({"package": package, "name": app["name"] if app else package,
                                "reason": reason})
        if refused:
            raise Refused(refused)
        _measure(snap, packages)

        results = []
        for package in packages:
            app = snap["apps"][package]
            action = "switch_off" if app["preinstalled"] else "uninstall"
            row = models.start(device_id, app, action)
            if action == "uninstall":
                status, detail = _apply(device_id, package, phone.uninstall, ("gone",))
            else:
                status, detail = _apply(device_id, package, phone.switch_off, ("off",))
            models.finish(row, status, detail)
            _activity(f"cleaner_{action}", device_id,
                      {"package": package, "name": app["name"], "status": status})
            results.append({"id": row, "package": package, "name": app["name"], "action": action,
                            "status": status, "detail": detail, "size_bytes": app["size"]})
        before = snap["space"]["free"]
        try:
            after = parse.space(phone.read(device_id, phone.FREE_SPACE))["free"]
        except phone.PhoneError:
            after = None
    return {"results": results, "free_before": before, "free_after": after,
            "freed_bytes": max(after - before, 0) if after is not None and before is not None else None}


# --------------------------------------------------------------------- history
def history(device_id):
    rows = models.history_for(device_id)
    for r in rows:
        r["can_undo"] = (r["action"] == "switch_off" and r["undone_at"] is None
                         and r["status"] != "failed")
        r["store_url"] = (rules.store_page(r["package"], r["installer"])
                          if r["action"] == "uninstall" and r["status"] == "done" else None)
    return rows


def undo(device_id, row_id):
    """Switch a switched-off app back on."""
    row = models.history_row(row_id)
    if not row or row["device_id"] != device_id:
        raise LookupError("That entry is not in this phone's history.")
    if row["action"] != "switch_off":
        raise ValueError("An uninstalled app comes back only from its store.")
    if row["undone_at"] is not None:
        raise ValueError("It is already switched back on.")
    if device_id not in phone.connected():
        raise NotConnected("This phone is not connected over USB or Wi-Fi debugging.")
    with _one_at_a_time(device_id):
        status, detail = _apply(device_id, row["package"], phone.switch_on, ("on", "asleep"))
    _activity("cleaner_undo", device_id,
              {"package": row["package"], "name": row["name"], "status": status})
    if status != "done":
        raise phone.PhoneError(detail)
    models.mark_undone(row_id)
    return {"package": row["package"], "name": row["name"], "status": "on"}
