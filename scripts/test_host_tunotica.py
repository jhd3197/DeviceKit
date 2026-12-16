"""Exercise the portable client, bundled Tunotica driver and publication-day rules in a clean Windows home."""
import argparse
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from urllib.request import Request

from devicekit_host import HTTP, api, file_digest


class Edition(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/edition":
            self.send_error(404)
            return
        self.server.reads += 1
        if callback := getattr(self.server, "before_reply", None):
            self.server.before_reply = None
            callback()
        now = datetime.now(timezone.utc)
        state = self.server.edition
        source = now - timedelta(days=1 if state == "stale" else 0)
        body = {"generated_at": now.isoformat(), "posts": [{"key": "piezas", "available": state != "unavailable",
                "text": "LOCAL-FIXTURE-CONTENT", "data_at": source.isoformat(), "reason": "LOCAL-FIXTURE-REASON"}]}
        payload = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def available_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def template_bindings(port, settings):
    base = "/api/automations"
    def post(path,data):
        return api(port,base+path,data)
    def reviewed(op,data):
        path = "/library/"+op
        preview = post(path,data)
        return post(path,{**data,"fingerprint":preview["fingerprint"],"commit":True})
    action = {"type":"whatsapp_post_channel","label":"LOCAL-FIXTURE-AUTHOR","config":{
        "channel":"LOCAL-FIXTURE-AUTHOR-CHANNEL","dry_run":"yes","post_key":"piezas"}}
    source = post("",{"name":"LOCAL-FIXTURE-AUTHOR","steps":[action]})["id"]
    token = post("/"+source+"/webhook-token",{})["token"]
    item = reviewed("save",{"copy":source,"name":"Weekly edition rehearsal"})["id"]
    exported = post("/library/export-bundle",{"item":item,"slug":"weekly-edition","release":1,"version":1})
    public = json.dumps(exported["bundle"])
    assert all(private not in public for private in ("LOCAL-FIXTURE",settings["feed_url"],token,source,"fixture-offline"))
    recipe = exported["bundle"]["recipe"]
    assert recipe["steps"][0]["config"]["dry_run"] == "yes"
    assert recipe["steps"][0]["config"]["channel"] == {"$input":"1.channel"}
    assert exported["bundle"]["requires"]["whatsapp_post_channel"]["slug"] == "devicekit-whatsapp"
    copies, options = [], []
    for number in (1,2):
        device = f"fixture-offline-{number}"
        args = {"item":item,"device":device,"inputs":{"1.channel":f"LOCAL-FIXTURE-DEST-{number}"}}
        flow = reviewed("install",args)["automation_id"]
        options.append(args)
        copies.append(flow)
        post("/schedules",{"automation_id":flow,"device_id":device,"interval_minutes":10080,"enabled":True})
    assert len(set(copies)) == 2
    def state(flow):
        return api(port,base+"/"+flow+"/activation")
    original = [state(flow) for flow in copies]
    # Add a visible ordered check to the source. The previous active copies stay on the reviewed release.
    updated = {"steps":[action,{"type":"wait","config":{"delay":1}}]}
    req = Request(f"http://127.0.0.1:{port}{base}/{source}",method="PUT",data=json.dumps(updated).encode(),
                  headers={"Content-Type":"application/json"})
    with HTTP.open(req,timeout=10) as response:
        assert response.status == 200
    reviewed("save",{"copy":source,"item":item,"name":"Weekly edition rehearsal with a wait"})
    reviewed("install",{**options[0],"copy":copies[0],"version":2})
    selected, retained = (state(flow) for flow in copies)
    assert len(selected["draft"]["steps"]) == 2 and len(retained["draft"]["steps"]) == 1
    assert selected["active_fingerprint"] == original[0]["active_fingerprint"] and selected["intervals"] == original[0]["intervals"]
    assert retained["draft_fingerprint"] == original[1]["draft_fingerprint"] and retained["active_fingerprint"] == original[1]["active_fingerprint"]
    assert retained["intervals"] == original[1]["intervals"]
    for number,proof in enumerate((selected,retained),1):
        assert proof["draft"]["steps"][0]["config"]["channel"] == f"LOCAL-FIXTURE-DEST-{number}"
    return {"updated_copy":copies[0],"retained_copy":copies[1],"updated_draft_steps":2,"retained_draft_steps":1,
            "schedules_preserved":2,"private_bindings_absent_from_export":True,"export_sha256":exported["sha256"]}


def verify(release, windows_client=False, fixture=None, retry_trial=False, trial_directory=None):
    archive = release / "DeviceKitHost.zip"
    checksum = (release / "DeviceKitHost.sha256").read_text().strip()
    assert file_digest(archive) == checksum
    trial = nullcontext(trial_directory) if trial_directory else tempfile.TemporaryDirectory(prefix="devicekit-host-release-")
    with trial as tmp:
        home = Path(tmp) / "edition"
        port = available_port()
        def command(*args, expect=True):
            launcher = (home if (home / "install.json").is_file() else release) / "devicekit_host.py"
            result = subprocess.run([sys.executable, "-B", str(launcher), args[0], "--home", str(home), *args[1:]],
                                    text=True, capture_output=True, timeout=300)
            if expect and result.returncode:
                raise AssertionError(result.stderr[-1200:])
            return result
        command("install", "--port", str(port), "--bundle", str(archive), "--sha256", checksum)
        try:
            command("start")
            driver = api(port, "/api/extensions/install", {"slug":"devicekit-whatsapp"}, timeout=45)
            assert driver["source"] == "builtin" and driver["version"] == "1.5.0", driver.get("version")
            with ThreadingHTTPServer(("127.0.0.1", 0), Edition) as feed:
                feed.edition, feed.reads = "current", 0
                thread = threading.Thread(target=feed.serve_forever, daemon=True)
                thread.start()
                try:
                    settings = {"feed_url": f"http://127.0.0.1:{feed.server_port}/edition", "daily_enabled": False,
                                "channel_name": "LOCAL-FIXTURE-CHANNEL", "device_id": "fixture-offline", "timezone": "UTC",
                                "dry_run": True}
                    if fixture:
                        from test_channel_fixture import PACKAGE
                        settings.update(device_id=fixture.serial,package=PACKAGE)
                    def configure(updates):
                        req = Request(f"http://127.0.0.1:{port}/api/extensions/devicekit-whatsapp/config",
                                      method="PUT", data=json.dumps(updates).encode(), headers={"Content-Type":"application/json"})
                        with HTTP.open(req, timeout=10) as response:
                            assert response.status == 200
                    configure(settings)
                    copies = template_bindings(port,settings)
                    command("remote", "init", "127.0.0.1", "--port", str(available_port()))
                    kit = home / "data/template-gateway/DeviceKit-client.zip"
                    if windows_client:
                        if retry_trial:
                            from build_client_kit import export
                            reviewed_kit = export(release, kit, Path(tmp) / "DeviceKit-client-Windows.zip")
                        else:
                            reviewed_kit = json.loads(command("remote", "kit", "--windows").stdout)
                        kit = Path(reviewed_kit["client_kit"])
                        assert file_digest(kit) == reviewed_kit["sha256"]
                    import zipfile
                    with zipfile.ZipFile(kit) as bundle:
                        if windows_client:
                            names = set(bundle.namelist())
                            assert {n for n in names if not n.startswith("runtime/")} == {"server.json","devicekit_remote.py","DeviceKitClient.cmd"}
                            assert "runtime/python.exe" in names and not any("site-packages" in n for n in names)
                        bundle.extractall(Path(tmp) / "client")
                    def client(*args, expect=True):
                        path = Path(tmp) / "client/devicekit_remote.py"
                        executable = [str(path.with_name("DeviceKitClient.cmd"))] if windows_client else [sys.executable, "-B", str(path)]
                        result = subprocess.run([*executable, *args], capture_output=True, text=True,
                            env={**os.environ, "LOCALAPPDATA":str(Path(tmp) / "client-private")}, timeout=215)
                        if expect and result.returncode:
                            raise AssertionError(result.stderr[-900:] + result.stdout[-500:])
                        return result
                    pairing = client("pair").stdout.split()[-1]
                    if windows_client:
                        local_key, = (Path(tmp) / "client-private/.devicekit-remote").glob("*.key")
                        assert local_key.read_bytes().startswith(b"dpapi1:")
                    command("remote", "approve", "edition", "tunotica-edition-check")
                    command("remote", "approve", "dry", "tunotica-channel-dry-run")
                    grants = ["edition", "dry"]
                    package_copy = None
                    if fixture:
                        installed = json.loads((home/"install.json").read_text())["current"]["release"]
                        file = home/"releases"/installed/"examples/template-packages/tunotica-channel-r4.devicekit.json"
                        def reviewed(action, data, *, commit=True):
                            path = "/api/automations/library/"+action
                            plan = api(port,path,data,timeout=60)
                            return api(port,path,{**data,"fingerprint":plan["fingerprint"],"commit":True},timeout=60) if commit else plan
                        source = reviewed("import-bundle",{"bundle":json.loads(file.read_text())})
                        package_copy = reviewed("install",{"item":source["id"],"device":fixture.serial,
                            "inputs":{"1.channel":settings["channel_name"]}})["automation_id"]
                        target = {"copy":package_copy,"device":fixture.serial,"mode":"fixed"}
                        ready = reviewed("phone-readiness",target,commit=False)
                        assert ready["readiness"]["ready"], ready["readiness"]["blockers"]
                        api(port,"/api/automations/library/assign-phone",{**target,"fingerprint":ready["fingerprint"]},timeout=60)
                        plan = json.loads(command("remote","review-package",package_copy).stdout)
                        assert plan["summary"]["channel_rehearsal"] and plan["phone"]["packages"].get(settings["package"])
                        assert plan["summary"]["actions"][0]["destination"] == settings["channel_name"]
                        command("remote","approve-package","installed-dry",package_copy,plan["fingerprint"])
                        grants.append("installed-dry")
                    command("remote", "grant", "fixture-pc", "127.0.0.1", pairing, *grants, "--expires-in-hours", "1")
                    command("remote", "start")
                    if windows_client:
                        doctor = json.loads(client("doctor").stdout)
                        assert doctor["tls_verified"] and doctor["local_ip"] == "127.0.0.1"
                    receipts = {}
                    def execute(name, expected, failed=False, *, screen=False, request_id=None, uncertain=False):
                        opts = ["--request-id",request_id] if request_id else []
                        result = client("run", name, *opts, expect=False)
                        assert "LOCAL-FIXTURE" not in result.stdout + result.stderr
                        if not result.stdout.strip():
                            raise AssertionError(result.stderr[-600:])
                        receipt = json.loads(result.stdout)
                        row = api(port, "/api/automations/runs/" + receipt["run_id"])
                        assert receipt["result"] == expected, (receipt, row.get("error"),
                            fixture.evidence() if screen else None)
                        assert bool(result.returncode) == failed, receipt
                        if screen:
                            assert row["device_id"] == fixture.serial
                            if name == "installed-dry":
                                assert row["automation_id"] == package_copy and row["trigger"]["remote_package"]
                                assert row["trigger"]["phone_assignment"]["android_user"] is not None
                            effects = row["trigger"].get("effects",[])
                            if expected == "dry_run_completed":
                                effect, = effects
                                assert effect["temporary_draft"] and effect["state"] == "confirmed"
                                assert receipt["draft_cleared"] is True and receipt["sent"] is False
                            elif uncertain:
                                effect, = effects
                                assert effect["temporary_draft"] and effect["state"] == "unconfirmed"
                                assert receipt["needs_review"] and "draft_cleared" not in receipt and "sent" not in receipt
                                assert row["review_state"] == "open"
                            else:
                                assert not effects
                        else:
                            assert not row["trigger"].get("screen") and not row["trigger"].get("effects")
                        receipts[expected] = receipt
                        print(f"{name}: {expected} ({receipt['run_id']})", file=sys.stderr, flush=True)
                        return receipt
                    edition = execute("edition", "edition_current")
                    assert edition["source_day"] == edition["expected_day"] == datetime.now(timezone.utc).date().isoformat()
                    composer = {}
                    if fixture:
                        # Switch only the test ADB transport after the worker checked the phone and before its first input.
                        fixture.reset("empty")
                        reconnects = []
                        feed.before_reply = lambda: reconnects.append(fixture.reconnect())
                        lost = execute("installed-dry","phone_disconnected",failed=True,screen=True)
                        observed = fixture.evidence()
                        assert len(reconnects) == 1 and observed["empty"] and not any(observed[k] for k in ("typed","cleared","submitted"))
                        composer["disconnected"] = {"run_id":lost["run_id"],"transport_generations":reconnects[0],**observed}
                        time.sleep(15.1)
                        scenarios = [("installed-dry","empty","dry_run_completed")] if retry_trial else [
                            ("dry","empty","dry_run_completed"), ("installed-dry","empty","dry_run_completed"),
                            ("installed-dry","existing","check_draft"), ("installed-dry","wrong","check_channel"),
                            ("installed-dry","switched","check_draft")]
                        for name, scenario, expected in scenarios:
                            fixture.reset(scenario)
                            token = str(uuid.uuid4())
                            reads = feed.reads
                            changed_channel = scenario == "switched"
                            lost_reply = name == "installed-dry" and scenario == "empty"
                            if lost_reply:
                                from test_host_remote import discard_accepted_receipt
                                accepted = discard_accepted_receipt(Path(tmp) / "client", Path(tmp) / "client-private", name, token, port)
                            result = execute(name, expected, failed=scenario!="empty", screen=True, request_id=token, uncertain=changed_channel)
                            if lost_reply:
                                assert result["run_id"] == accepted
                            if scenario == "empty" or changed_channel:
                                repeated = execute(name, expected, failed=changed_channel, screen=True, request_id=token, uncertain=changed_channel)
                                assert repeated["run_id"] == result["run_id"] and feed.reads == reads + 1
                            observation = fixture.evidence()
                            assert observation["submitted"] == 0
                            assert observation["typed"] == int(scenario in ("empty", "switched"))
                            assert observation["cleared"] == int(scenario=="empty")
                            assert observation["existing_preserved"] == (scenario=="existing")
                            assert observation["empty"] == (scenario in ("empty","wrong"))
                            composer[name+"/"+scenario] = {"run_id":result["run_id"],"lost_reply_recovered":lost_reply,**observation}
                            time.sleep(15.1)
                    feed.edition = "unavailable"
                    execute("dry", "post_unavailable")
                    time.sleep(15.1)
                    feed.edition = "stale"
                    execute("dry", "stale_edition", failed=True)
                    configure({"timezone": "America/Caracas"})
                    changed = client("run", "edition", expect=False)
                    assert changed.returncode and "review" in changed.stderr, changed.stderr
                    if fixture:
                        changed = client("run", "installed-dry", expect=False)
                        assert changed.returncode and "review" in changed.stderr, changed.stderr
                    expected_reads = 4 + len(scenarios) if fixture else 3
                    assert feed.reads == expected_reads, feed.reads
                    return {"driver": driver["version"], "feed_requests": feed.reads, "preflight_screen_actions":0,
                            "windows_client":windows_client,"android_composer":composer,
                            "changed_settings_blocked": True, "receipts": receipts,"template_bindings":copies}
                finally:
                    feed.shutdown()
                    thread.join()
        finally:
            command("stop")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--windows-client", action="store_true", help="Run the standalone Windows client with its own Python runtime")
    parser.add_argument("--emulator",help="Exercise the current edition on this disposable Android emulator")
    parser.add_argument("--fixture-apk",type=Path,help="Built APK for the offline DeviceKit sample-channel app")
    parser.add_argument("--retry-trial",action="store_true",
                        help="Focus the emulator checks on transport loss and recovering a lost client response")
    args = parser.parse_args()
    if bool(args.emulator) != bool(args.fixture_apk):
        parser.error("Use --emulator and --fixture-apk together.")
    if args.retry_trial and not args.emulator:
        parser.error("Use --retry-trial with the offline Android fixture.")
    from test_channel_fixture import connected
    # Stop the private ADB server before Windows cleans up the host log or the runtime it used.
    with tempfile.TemporaryDirectory(prefix="devicekit-host-release-") as trial_directory:
        with (connected(args.emulator,args.fixture_apk) if args.emulator else nullcontext()) as fixture:
            proof = verify(args.release.resolve(), args.windows_client, fixture, args.retry_trial, trial_directory)
    print(json.dumps(proof, indent=2))
