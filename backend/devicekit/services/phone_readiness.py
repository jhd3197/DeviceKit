"""Read Android user and display evidence from one ADB transport without changing the phone."""
import hashlib
import json
import re

from devicekit.services import reader_action

PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")


def _recorded_versions(documents):
    """Collect version-pinned controls from step lists. Branches check the chosen step at dispatch."""
    from devicekit.services.screen_actions import RESOURCE
    versions = {}
    for doc in documents:
        if doc.get("graph"):
            continue
        for step in doc.get("steps") or ():
            config = step.get("config") or {}
            if step.get("disabled") or step.get("type") != "tap_by_resource_id":
                continue
            resource, version = config.get("resource_id"), config.get("selector_version")
            if isinstance(resource, str) and RESOURCE.fullmatch(resource) and type(version) is int and 0 <= version < 2**63:
                package = resource.split(":id/", 1)[0]
                if PACKAGE.fullmatch(package):
                    versions.setdefault(package, set()).add(version)
    return versions


def required_packages(*documents):
    packages = set(_recorded_versions(documents))
    for doc in documents:
        if reader_action.steps(doc) or reader_action.steps(doc,("collect_reader_reminders",)):
            packages.add(reader_action.READER)
        for step in (doc.get("graph") or {}).get("nodes", doc.get("steps") or []):
            if step.get("type") in ("open_app", "dk.open_app"):
                value = (step.get("config") or {}).get("package")
                if isinstance(value, str) and PACKAGE.fullmatch(value):
                    packages.add(value)
    return sorted(packages)


def version_ranges(*documents):
    ranges = {}
    if any(reader_action.steps(doc, ("collect_reader_reminders",)) for doc in documents):
        ranges[reader_action.READER] = [6, 6]
    elif any(reader_action.steps(doc, reader_action.READ_TYPES) for doc in documents):
        ranges[reader_action.READER] = list(reader_action.READ.action.versions)
    for package, versions in _recorded_versions(documents).items():
        # A draft and an active revision can target different versions. Each queued run
        # carries its own revision and gets the corresponding exact check at dispatch.
        if len(versions) == 1:
            version, = versions
            low, high = ranges.get(package, (version, version))
            ranges[package] = [max(low, version), min(high, version)]
    return ranges


def check_versions(report, ranges):
    blockers = list(report["blockers"])
    for pkg, (low, high) in ranges.items():
        code = report["packages"].get(pkg)
        if low > high:
            blockers.append(f"The reviewed actions require incompatible versions of {pkg}.")
        elif code is not None and low == high and code != low:
            blockers.append(f"{pkg} version code {code} differs from the reviewed version {low}.")
        elif code is not None and not low <= code <= high:
            blockers.append(f"{pkg} version code {code} is outside the reviewed range {low}–{high}.")
    return {**report, "ready": not blockers, "blockers": blockers}


def _keyguard(raw):
    """Only read the immediate delegate fields. Other windows also report 'showing'."""
    header_indent = None
    child_indent = None
    fields = {}
    for line in raw.splitlines():
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if stripped.strip() == "KeyguardServiceDelegate":
            header_indent = indent
            continue
        if header_indent is None or not stripped:
            continue
        if indent <= header_indent:
            break
        if child_indent is None:
            child_indent = indent
        if indent == child_indent:
            key, _, value = stripped.partition("=")
            fields[key] = value.strip()
    return fields


def inspect(client, device, connection, packages=(), diagnostics=False, *, optional_packages=()):
    """Use the transport generation for every command; never run app-supplied shell text."""
    identity, transport = connection
    if not str(transport).isascii() or not str(transport).isdecimal():
        return {"ready": False, "blockers": ["ADB transport unavailable."], "android_user": None,
                "foreground_user": None, "user_serial": None, "locked": None, "awake": None,
                "packages": {pkg: None for pkg in (*packages, *optional_packages)}, **({"free_bytes": None} if diagnostics else {})}
    def shell(*args):
        return client.run_adb_command(["-t", str(transport), "shell", *args])
    user_raw = shell("am", "get-current-user").strip()
    user = int(user_raw) if re.fullmatch(r"[0-9]{1,9}", user_raw) else None
    serials = set(re.findall(rf"UserInfo\{{{user}:[^\n}}]*\}}[^\n]*?\bserialNo=(\d+)", shell("dumpsys", "user")))
    serial = int(serials.pop()) if len(serials) == 1 else None
    activities = shell("dumpsys", "activity", "activities")
    def resumed_users(key):
        return {int(id_) for id_ in re.findall(rf"\b{key}\s*[:=]\s*ActivityRecord\{{[^\n}}]*?\bu(\d+)\s", activities)}
    foreground = resumed_users("topResumedActivity") or resumed_users("mResumedActivity")
    foreground_user = next(iter(foreground)) if len(foreground) == 1 else None
    fields = _keyguard(shell("dumpsys", "window", "policy"))
    locked = None
    if fields.get("showing") in ("true", "false"):
        locked = fields["showing"] == "true" or fields.get("inputRestricted") == "true"
    awake = fields.get("screenState") == "SCREEN_STATE_ON" if fields.get("screenState") else None
    blockers = []
    if user is None or serial is None:
        blockers.append("Android user identity could not be confirmed.")
    if foreground_user is None or foreground_user != user:
        blockers.append("Bring the intended Android user to the foreground.")
    if locked is not False or awake is not True:
        blockers.append("Wake and unlock the phone, then check readiness again.")
    versions = {}
    for pkg in dict.fromkeys((*packages, *optional_packages)):
        if not isinstance(pkg, str) or not PACKAGE.fullmatch(pkg):
            raise ValueError("Expected an Android package name.")
        listing = shell("pm", "list", "packages", "-e", "--show-versioncode", "--user", str(user), pkg) if user is not None else ""
        match = re.search(rf"^package:{re.escape(pkg)}\s+versionCode:(\d+)\s*$", listing, re.M)
        versions[pkg] = int(match[1]) if match else None
        if not match and pkg in packages:
            blockers.append(f"Could not verify an enabled {pkg} installation for this Android user.")
    report = {"android_user": user, "user_serial": serial, "foreground_user": foreground_user,
              "locked": locked, "awake": awake, "packages": versions}
    if diagnostics:
        space = shell("df", "-k", "/data")
        # df was asked for one path. Modern Android may name its backing mount /data/user/0.
        available = re.findall(r"^\S+[ \t]+\d+[ \t]+\d+[ \t]+(\d+)[ \t]+\d+%[ \t]+/\S*\s*$", space, re.M)
        report["free_bytes"] = int(available[0]) * 1024 if len(available) == 1 else None
    if client.screen_connection(device) != (identity, transport):
        blockers.append("The phone connection changed during the check.")
    return {**report, "ready": not blockers, "blockers": blockers}


def review_key(workflow, device, connection, report):
    from devicekit.services.activation import revision_hash
    evidence = [workflow["id"], revision_hash(workflow), revision_hash(workflow.get("active_revision") or {}),
                workflow.get("phone_assignment"),
                device, connection, report.get("android_user"), report.get("user_serial"), report.get("packages")]
    return hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()


def health_report(client, config, device):
    from devicekit.services.run_outcomes import BlockRun
    connection = client.screen_connection(device)
    if not connection or not re.fullmatch(r"[0-9]+", str(connection[1])):
        raise BlockRun("phone_disconnected", "Reconnect the assigned phone to collect its health report.")
    report = inspect(client, device, connection, diagnostics=True)
    battery = client.run_adb_command(["-t", str(connection[1]), "shell", "dumpsys", "battery"])
    if client.screen_connection(device) != connection:
        raise BlockRun("phone_disconnected", "The phone connection changed while collecting its health report.")
    def measurement(key):
        match = re.search(rf"^\s*{key}:\s*(-?[0-9]{{1,8}})\s*$", battery, re.M)
        return int(match[1]) if match else None
    level, scale, temperature, status = map(measurement, ("level", "scale", "temperature", "status"))
    percent = round(level * 100 / scale) if scale and level is not None and 0 <= level <= scale else None
    return {"battery_percent": percent, "charging": status in (2, 5) if status in (2, 3, 4, 5) else None,
            "temperature_c": temperature / 10 if temperature is not None else None,
            "free_bytes": report["free_bytes"], "awake": report["awake"], "locked": report["locked"],
            "foreground_confirmed": report["user_serial"] is not None and report["android_user"] is not None
            and report["android_user"] == report["foreground_user"], "ready": report["ready"]}
