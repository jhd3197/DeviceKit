"""What is junk, what is untouchable, and why, in words a person can act on.

``protection`` answers first and always wins. ``classify`` then puts an app in at most one group.
Both work on a :func:`cleaner.snapshot`, never on the phone, and the same two functions decide what
the page shows and what the API accepts.
"""
import json
import os
from datetime import datetime

_DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def _load(name):
    with open(os.path.join(_DATA, name), encoding="utf-8") as fh:
        return json.load(fh)


AD_APPS = _load("ad_apps.json")["apps"]
KNOWN = _load("known_apps.json")
STORES = KNOWN["stores"]

DAY = 86400
KEPT = "You chose to keep it"
# An app that arrived this soon after its store was on screen was most likely picked by a person.
# Long on purpose: someone can queue several downloads and put the phone down.
BY_HAND_WINDOW = 2 * 3600

GROUPS = (
    ("self_installed", "Installed itself",
     "Came from an app store and was never opened."),
    ("ad_apps", "Ad apps",
     "Carrier and phone-maker apps that advertise and install other apps. If one stays on, the "
     "games you remove can come back."),
    ("never_opened", "Never opened",
     "Nobody has opened these since they were installed."),
    ("unused", "Not used in months",
     "Not opened for {days} days or more."),
    ("worth_a_look", "Worth a look",
     "Apps with special access to the phone, or that did not come from a store. Many are fine: "
     "check that you know them."),
)


def matches(package, pattern):
    if not pattern.endswith("*"):
        return package == pattern
    stem = pattern[:-1]
    return package.startswith(stem) or package == stem.rstrip(".")


def ad_app(package):
    return next((a for a in AD_APPS if matches(package, a["match"])), None)


def store(installer):
    """The store behind an ``installerPackageName``, or ``None`` for anything that is not one."""
    if not installer:
        return None
    if installer in STORES:
        return STORES[installer]
    ad = ad_app(installer)
    return {"label": f"{ad['maker']}'s ad app", "kind": "maker"} if ad else None


def store_page(package, installer):
    page = (store(installer) or {}).get("page")
    return page.format(package=package) if page else None


def day(when, tz):
    d = datetime.fromtimestamp(when, tz)
    return f"{d.day} {d:%b %Y}"


# ------------------------------------------------------------------ protection
def protection(app, snap):
    """Why this app must not be touched, or ``None``."""
    package = app["package"]
    for reason, patterns in KNOWN["core"].items():
        if any(matches(package, p) for p in patterns):
            return reason
    if package in snap["driven"]:
        return f"DeviceKit uses it: {snap['driven'][package]}"
    if package in snap["home"]:
        return "It is the phone's home screen"
    if package in snap["keyboard"]:
        return "It is the phone's keyboard"
    if package in snap["keep"]:
        return KEPT
    if package in snap["defaults"]:
        return "The phone uses it as a default app"
    if app["preinstalled"] and package not in snap["icons"] and not ad_app(package):
        return "Part of the phone's system"
    return None


# -------------------------------------------------------------------- grouping
def chosen_by_hand(app, snap):
    """Was the store on screen shortly before the app arrived? ``None`` when the phone's event log
    (about a day) no longer covers that moment."""
    when, start = app["first_install"], snap["usage"]["events_since"]
    if not when or not start or when < start:
        return None
    seen = snap["usage"]["shown"].get(app["installer"], [])
    return any(when - BY_HAND_WINDOW <= t <= when + 120 for t in seen)


def access(package, snap):
    """Special access the user granted, or that came with the app."""
    out = []
    if package in snap["admins"]:
        out.append("It administers the phone, so it can lock it or erase it.")
    if package in snap["accessibility"]:
        out.append("It has accessibility access: it can read the screen and tap for you.")
    if package in snap["notifications"]:
        out.append("It can read your notifications.")
    return out


def classify(app, snap):
    """``{"group", "reasons", "preselect"}`` for an app worth showing, else ``None``."""
    package, tz, now = app["package"], snap["tz"], snap["now"]
    came_from = store(app["installer"])
    arrived = app["first_install"]
    last = snap["usage"]["last"].get(package)
    since = snap["usage"]["since"]
    has_icon = package in snap["icons"] or (not snap["icons"] and not app["preinstalled"])
    granted = access(package, snap)

    def found(group, *reasons, preselect=False):
        return {"group": group, "reasons": list(reasons), "preselect": preselect}

    ad = ad_app(package)
    if ad:
        if app["state"] == "off":
            return found("ad_apps", ad["why"], "It is already switched off.")
        return found("ad_apps", ad["why"], *granted, preselect=True)
    if app["state"] == "off":
        return None

    untouched = last is None and (not app["opened"] or bool(arrived and since and arrived >= since))

    if untouched and has_icon and arrived and came_from and not app["preinstalled"] and not granted:
        by_hand, where, on = chosen_by_hand(app, snap), came_from["label"], day(arrived, tz)
        if by_hand:
            return found("never_opened",
                         f"Someone installed it from {where} on {on}. It has not been opened yet.")
        if by_hand is False:
            return found("self_installed",
                         f"Arrived from {where} on {on} with the store closed. Never opened.",
                         preselect=True)
        if came_from["kind"] == "maker":
            return found("self_installed", f"Came from {where} on {on}. Never opened.", preselect=True)
        return found("self_installed", f"Came from {where} on {on}. Never opened.",
                     "If you installed it yourself, press Keep.")

    idle = _idle(last, arrived, since, now, snap["unused_days"], tz)
    if granted or (arrived and not came_from and not app["preinstalled"]):
        reasons = list(granted)
        if not came_from and not app["preinstalled"]:
            reasons.append("It did not come from an app store.")
        if not has_icon:
            reasons.append("It has no icon, so it only runs in the background.")
        return found("worth_a_look", *reasons,
                     *([] if not has_icon else ["Never opened."] if untouched else idle))
    if untouched and has_icon:
        return found("never_opened", "Never opened.")
    if idle and has_icon:
        return found("unused", *idle)
    return None


def _idle(last, arrived, since, now, days, tz):
    """Reason list: one line when the app has gone ``days`` without use, else empty."""
    if last:
        return [f"Last opened on {day(last, tz)}."] if now - last > days * DAY else []
    start = max(since or 0, arrived or 0)
    if start and now - start > days * DAY:
        return [f"No use since {day(start, tz)}, when the phone's record starts."]
    return []
