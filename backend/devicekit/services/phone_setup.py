"""Local setup checks for ADB, the foreground Android user and enrolled Reader installations."""
import re
import time

from devicekit.db import session_scope
from devicekit.services import agent_screens, app_accounts, phone_readiness, reader_action, workflow_screen
from devicekit.services.run_reviews import owner_scope


def inventory(client):
    try:
        output = client.run_adb_command(["devices", "-l"])
    except OSError:
        return "unavailable", []
    if "List of devices attached" not in output.splitlines():
        return "unavailable", []
    devices = []
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[1] not in {"device", "unauthorized", "offline", "recovery", "sideload", "bootloader"}:
            continue
        name, state = fields[:2]
        if not name.isprintable() or len(name) > 200:
            continue
        if name.startswith("emulator-"):
            transport = "Emulator"
        elif any(field.startswith("usb:") for field in fields[2:]):
            transport = "USB"
        elif ":" in name or "._adb-tls-connect._tcp" in name:
            transport = "Network ADB"
        else:
            transport = "ADB"
        devices.append({"id": name, "state": state, "transport": transport})
    return "available", devices


def paired(client, scope):
    manager = getattr(client, "reader_sessions", None)
    session = manager.status() if manager else {}
    with session_scope() as db:
        links = []
        for choice in agent_screens.choices(db, scope):
            try:
                link, agent = agent_screens.binding(db, scope, choice["id"])
            except ValueError:
                links.append({"device":choice["device"],"android_user":choice["android_user"],"heartbeat":"relink",
                              "reader_session":"closed"})
                continue
            age = time.time() - agent.last_heartbeat if agent.last_heartbeat else None
            recent = agent.online and age is not None and 0 <= age <= agent_screens.FRESH_SECONDS
            state = "closed"
            if session.get("active") and session.get("link") == link.generation:
                state = "connected" if session.get("connected") else "awaiting_phone"
            links.append({"device":link.device, "android_user":link.android_user,
                          "heartbeat":"recent" if recent else "stale", "reader_session":state})
    return links


def inspect_phone(client, device, scope):
    with workflow_screen.external_screen(client, device) as verify:
        connection = client.screen_connection(device)
        verify()
        if not connection:
            raise workflow_screen.ScreenUnavailable("Reconnect the selected phone.")
        state = phone_readiness.inspect(client, device, connection, diagnostics=True,
                                       optional_packages=(reader_action.READER,agent_screens.PACKAGE))
        transport = str(connection[1])
        def number(*args):
            raw = client.run_adb_command(["-t",transport,"shell",*args]).strip()
            return int(raw) if re.fullmatch(r"[0-9]{1,12}",raw) else None

        sdk = number("getprop","ro.build.version.sdk")
        device_time = number("date","+%s")
        clock_offset = round(device_time - time.time()) if device_time else None
        version = state["packages"].get(reader_action.READER)
        names = []
        account = "unsupported"
        if version is not None and version >= 3:
            account = "phone_not_ready"
            if state["ready"]:
                try:
                    marker = app_accounts.read_marker(client,device,connection,state["android_user"])
                except app_accounts.AccountChanged:
                    account = "unconfirmed"
                else:
                    with session_scope() as db:
                        ids = app_accounts.active_on_phone(db,scope,connection[0],state["user_serial"],marker)
                        names = [choice["name"] for choice in app_accounts.choices(db,scope) if choice["id"] in ids]
                    account = "verified" if names else "unnamed"
        verify()
        low, high = reader_action.READ.action.versions
        return {**state,"android_api":sdk,"clock_offset_seconds":clock_offset,
                "reader_profile":account,"profile_names":names,
                "supported_versions":{"mark_read":version is not None and low <= version <= high,
                                      "agent_item_check":version in (5,6) and sdk is not None and sdk >= 31,
                                      "reminder_collection":version == 6 and sdk is not None and sdk >= 31}}


def report(client, workspace, data):
    if not isinstance(data, dict) or data.keys() - {"device"}:
        raise ValueError("Select a phone from the local ADB inventory.")
    name = data.get("device")
    if name is not None and (not isinstance(name,str) or not name or len(name) > 200):
        raise ValueError("Choose a listed ADB device.")
    scope = owner_scope(workspace)
    adb, devices = inventory(client)
    output = {"adb":adb,"devices":devices,"paired":paired(client,scope)}
    if name is None:
        return output
    selected = next((d for d in devices if d["id"] == name),None)
    if not selected:
        return {**output,"selection":{"state":"missing","guidance":"Reconnect the selected phone to this host."}}
    if selected["state"] != "device":
        guidance = ("Unlock the phone and accept Android’s USB debugging prompt." if selected["state"] == "unauthorized"
                    else "Reconnect the phone and wait for Android to finish starting.")
        return {**output,"selection":{"state":selected["state"],"guidance":guidance}}
    try:
        return {**output,"selection":{"state":"inspected",**inspect_phone(client,name,scope)}}
    except workflow_screen.ScreenUnavailable as exc:
        return {**output,"selection":{"state":"unavailable","guidance":str(exc)}}
