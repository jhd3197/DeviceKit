"""Turn adb output into plain data. No adb and no decisions here, so every function is tested
against output recorded from a real phone.

The phone prints local times without a zone, so anything with a date needs the phone's UTC offset
(``date +%z``). Phones also date the apps they ship with to a made-up day (2008, 1970): those come
back as ``None``, meaning "came with the phone".
"""
import json
import re
from datetime import datetime, timedelta, timezone

PACKAGE = re.compile(r"^[A-Za-z]\w*(\.\w+)+$")
_FACTORY = datetime(2010, 1, 1, tzinfo=timezone.utc).timestamp()
_OFF = {"2", "3"}                     # switched off by an app or by the user
_ASLEEP = "4"                         # "disabled until used": Samsung's deep sleep. A tap wakes it.


def zone(text):
    m = re.fullmatch(r"([+-])(\d\d):?(\d\d)", (text or "").strip())
    if not m:
        return timezone.utc
    delta = timedelta(hours=int(m[2]), minutes=int(m[3]))
    return timezone(-delta if m[1] == "-" else delta)


def moment(text, tz):
    """``2026-12-16 04:45:39`` in the phone's zone -> epoch seconds, or ``None`` for no date."""
    try:
        value = datetime.strptime((text or "").strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz).timestamp()
    except ValueError:
        return None
    return value if value >= _FACTORY else None


def sections(text):
    """Split ``@@name`` blocks into ``{name: text}``."""
    out, name = {}, None
    for line in text.splitlines():
        if line.startswith("@@"):
            name = line[2:].strip()
            out[name] = []
        elif name is not None:
            out[name].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def packages(text, tz):
    """``{package: {...}}`` from ``dumpsys package``. The "Hidden system packages" part repeats
    preinstalled apps that were updated, with the old factory copy's data, so it is dropped."""
    out, app = {}, None
    for line in text.splitlines():
        if line.startswith("Hidden system packages"):
            break
        m = re.match(r"  Package \[([^\]]+)\]", line)
        if m:
            app = out.setdefault(m[1], {
                "package": m[1], "preinstalled": False, "installer": None, "first_install": None,
                "version": None, "path": None, "installed": True, "opened": True, "state": "on"})
            dated = False
            continue
        if app is None:
            continue
        key, _, value = line.strip().partition("=")
        if key == "flags":
            app["preinstalled"] |= "SYSTEM" in value.strip("[] ").split()
        elif key == "installerPackageName":
            app["installer"] = value.strip() if value.strip() not in ("", "null") else None
        elif key == "versionName":
            app["version"] = value.strip()
        elif key == "codePath":
            app["path"] = value.strip()
            # Language packs and the like sit outside /data/app and lack the SYSTEM flag.
            app["preinstalled"] |= not app["path"].startswith(("/data/app/", "/mnt/expand/"))
        elif key == "firstInstallTime" and not dated:
            app["first_install"], dated = moment(value, tz), True
        elif line.startswith("    User 0:") and "installed=" in line:      # a bare one follows
            flag = dict(re.findall(r"(\w+)=(\S+)", line))
            app["installed"] = flag.get("installed") != "false"
            app["opened"] = flag.get("notLaunched") != "true"
            code = flag.get("enabled", "0")
            app["state"] = "off" if code in _OFF else "asleep" if code == _ASLEEP else "on"
    return {name: a for name, a in out.items() if a["installed"]}


def usage(text, tz):
    """When each app was last on screen, plus how far back the phone remembers.

    ``last``: package -> epoch. ``shown``: package -> every time it came to the front that the
    event log still holds (about a day). ``since``: start of the oldest usage file. ``events_since``:
    start of the event log."""
    last, shown, since, events_since = {}, {}, None, None
    for line in text.splitlines():
        m = re.match(r"\s+(\d{12,})=", line)
        if m:
            start = int(m[1]) / 1000
            since = start if since is None else min(since, start)
            continue
        package = re.search(r"\bpackage=(\S+)", line)
        if not package:
            continue
        if " type=" in line:
            when = moment((re.search(r'time="([^"]+)"', line) or [None, ""])[1], tz)
            if when:
                events_since = when if events_since is None else min(events_since, when)
            if "type=ACTIVITY_RESUMED" not in line:
                continue
            if when:
                shown.setdefault(package[1], []).append(when)
        else:
            when = moment((re.search(r'lastTime(?:Used)?="([^"]+)"', line) or [None, ""])[1], tz)
        if when:
            last[package[1]] = max(when, last.get(package[1], 0))
    return {"last": last, "shown": shown, "since": since, "events_since": events_since}


def sizes(text):
    """App plus data bytes per package. The phone counts this about once a day, so a new app is
    missing and the rest are approximate."""
    rows = {}
    for line in text.splitlines():
        key, _, value = line.partition(": ")
        try:
            rows[key] = json.loads(value)
        except ValueError:
            continue
    names, code, data = (rows.get(k) or [] for k in ("Package Names", "App Sizes", "App Data Sizes"))
    if not names or len(code) != len(names) or len(data) != len(names):
        return {}
    return {n: int(c) + int(d) for n, c, d in zip(names, code, data)}


def folder_sizes(text):
    """``du -sk`` output -> ``{path: bytes}``."""
    return {m[2]: int(m[1]) * 1024 for m in re.finditer(r"(?m)^(\d+)\s+(/\S+)$", text)}


def model(text):
    """``Galaxy A03s (SM-S134DL)``: the phone's name and model number, or what there is of them."""
    parts = [p.strip() for p in (text or "").splitlines() if p.strip() and p.strip() != "null"]
    return f"{parts[0]} ({parts[1]})" if len(parts) > 1 and parts[0] != parts[1] else "".join(parts[:1])


def space(text):
    """Free and total bytes of the data partition, from ``df -k /data``."""
    m = re.search(r"(?m)^\S+\s+(\d+)\s+(\d+)\s+(\d+)\s+\d+%", text)
    return {"total": int(m[1]) * 1024, "free": int(m[3]) * 1024} if m else {"total": None, "free": None}


def components(text):
    """Packages named as ``package/Class``, one per line or separated by colons."""
    found = []
    for item in re.split(r"[:\s]+", text or ""):
        name = item.partition("/")[0]
        if "/" in item and PACKAGE.match(name) and name not in found:
            found.append(name)
    return found


def roles(text):
    """Default apps: ``{role: [packages]}`` (phone, messages, browser...)."""
    out, role = {}, None
    for key, value in re.findall(r"(name|holders)=(\S+)", text or ""):
        if key == "name":
            role = value.rpartition(".")[2]
        elif role:
            out[role] = [p for p in re.split(r"[,\[\]]", value) if PACKAGE.match(p)]
    return out


def admins(text):
    """Apps that administer the phone: device admins, plus a device or profile owner."""
    found, inside = [], False
    for line in (text or "").splitlines():
        owner = re.search(r"admin=ComponentInfo\{([\w.]+)/", line)
        if owner:
            found.append(owner[1])
        elif re.match(r"  \S", line):
            inside = line.strip().startswith("Enabled Device Admins")
        elif inside:
            found += components(line.strip().rstrip(":"))
    return list(dict.fromkeys(found))


def names(text):
    """App names as the home screen shows them. The dump lists the current icons first and its own
    change log after, so the first name seen for a package is the current one."""
    out = {}
    for line in text.splitlines():
        for pattern, package, title in (
                (r"title=(.+?) componentName=ComponentInfo\{([\w.]+)/", 2, 1),
                (r"ComponentInfo\{([\w.]+)/[^}]*\}[^\n]*? title=(.+?) (?:hidden|screenType|user|contentDescription)=", 1, 2)):
            for m in re.finditer(pattern, line):
                if m[title] != "null":
                    out.setdefault(m[package], m[title])
    return out


_FILLER = {"com", "org", "net", "android", "app", "apps", "mobile", "client", "free", "google", "samsung", "sec"}


def guess_name(package):
    """A readable stand-in when no name is known: ``com.acme.photo_editor.free`` -> Photo Editor."""
    parts = [p for p in package.split(".") if p.lower() not in _FILLER] or package.split(".")
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", parts[-1]).replace("_", " ").split()
    return " ".join(w[:1].upper() + w[1:] for w in words) or package
