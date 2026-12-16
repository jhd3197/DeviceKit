"""Manage a single, least-privileged logon task for an installed Windows host."""
import csv
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from xml.etree import ElementTree as ET

NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def account_sid():
    output = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True)
    sid = list(csv.reader(output.splitlines()))[0][-1]
    if not sid.startswith("S-1-"):
        raise ValueError("Could not identify the current Windows account.")
    return sid


def expected(home, config):
    pythonw = home / "releases" / config["current"]["release"] / "runtime/pythonw.exe"
    if not pythonw.is_file():
        pythonw = Path(sys.base_prefix) / "pythonw.exe"
    if not pythonw.is_file():
        raise ValueError("The Python installation does not contain pythonw.exe.")
    return str(pythonw), subprocess.list2cmdline(["-B", str(home / "devicekit_host.py"), "start", "--home", str(home)])


def task_xml(home, config):
    executable, arguments = expected(home, config)
    ET.register_namespace("", NS)
    def node(parent, name, value=None, **attrs):
        child = ET.SubElement(parent, "{" + NS + "}" + name, attrs)
        child.text = value
        return child
    task = ET.Element("{" + NS + "}Task", {"version":"1.2"})
    node(node(task, "RegistrationInfo"), "Description", "Start local DeviceKit Host " + config["instance"])
    sid = account_sid()
    trigger = node(node(task, "Triggers"), "LogonTrigger")
    node(trigger, "UserId", sid)
    principal = node(node(task, "Principals"), "Principal", id="Owner")
    node(principal, "UserId", sid)
    node(principal, "LogonType", "InteractiveToken")
    node(principal, "RunLevel", "LeastPrivilege")
    settings = node(task, "Settings")
    node(settings, "MultipleInstancesPolicy", "IgnoreNew")
    node(settings, "DisallowStartIfOnBatteries", "false")
    node(settings, "StopIfGoingOnBatteries", "false")
    node(settings, "ExecutionTimeLimit", "PT0S")
    action = node(node(task, "Actions", Context="Owner"), "Exec")
    node(action, "Command", executable)
    node(action, "Arguments", arguments)
    node(action, "WorkingDirectory", str(home))
    return ET.tostring(task, encoding="utf-16", xml_declaration=True)


def manage(home, config, mode):
    if os.name != "nt":
        raise ValueError("Automatic logon startup requires Windows Task Scheduler.")
    identifier = config["instance"]
    marker = home / "logon-task.json"
    name = "DeviceKit Host " + identifier
    scheduler = str(Path(os.environ["SystemRoot"]) / "System32/schtasks.exe")
    query = subprocess.run([scheduler, "/query", "/tn", name, "/xml"], capture_output=True)
    if query.returncode == 0:
        contents = query.stdout
        encoding = "utf-16" if contents.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\0" in contents[:6] else "utf-8-sig"
        tree = ET.fromstring(contents.decode(encoding))
        action = tree.findall(".//t:Actions/t:Exec", {"t": NS})
        executable, arguments = expected(home, config)
        owned = {os.path.normcase(executable), os.path.normcase(str(Path(sys.base_prefix) / "pythonw.exe"))}
        if marker.is_file():
            previous = json.loads(marker.read_text(encoding="utf-8"))
            if previous.get("instance") == identifier:
                owned.add(os.path.normcase(previous["executable"]))
        actions = tree.find(".//t:Actions", namespaces={"t": NS})
        command = action[0].findtext("t:Command", namespaces={"t": NS}) if action else ""
        if (len(action) != 1 or len(actions) != 1 or tree.findtext(".//t:Description", namespaces={"t": NS}) != "Start local DeviceKit Host " + identifier
                or os.path.normcase(command or "") not in owned
                or action[0].findtext("t:Arguments", namespaces={"t": NS}) != arguments):
            raise ValueError("Another task already uses this name. Its settings have been preserved.")
        if mode == "off":
            subprocess.run([scheduler, "/delete", "/tn", name, "/f"], check=True, stdout=subprocess.DEVNULL)
            marker.unlink(missing_ok=True)
        return {"autostart": mode != "off"}
    if mode != "on":
        return {"autostart": False}
    with tempfile.TemporaryDirectory(dir=home) as scratch:
        manifest = Path(scratch) / "task.xml"
        manifest.write_bytes(task_xml(home, config))
        subprocess.run([scheduler, "/create", "/tn", name, "/xml", str(manifest)], check=True, stdout=subprocess.DEVNULL)
        from devicekit_host import write_json
        write_json(marker, {"instance": identifier, "executable": expected(home, config)[0]})
    return manage(home, config, "status")
