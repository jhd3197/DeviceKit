"""Exercise the shipped client kit against the packaged host and its real queue over loopback TLS."""
import argparse
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import uuid
import zipfile

from devicekit_host import api


def discard_accepted_receipt(client_dir, private_dir, name, key, port):
    # Use a separate client process so the simulated lost response cannot affect
    # the host, the fixture feed or the HTTP requests used to check its history.
    interpreter = client_dir / "runtime/python.exe"
    result = subprocess.run([str(interpreter) if interpreter.is_file() else sys.executable, "-B",
                             str(Path(__file__).resolve()), "--discard-test-receipt", str(client_dir), name, key],
                            env={**os.environ, "LOCALAPPDATA":str(private_dir)}, text=True, capture_output=True, timeout=40)
    assert result.returncode and "Test closed the accepted response" in result.stderr, result.stderr[-500:]
    assert not result.stdout.strip() and "Run ID:" not in result.stderr
    rows = api(port, "/api/automations/runs?limit=50")["runs"]
    accepted, = [row["id"] for row in rows if (row.get("trigger") or {}).get("request_id") == key]
    return accepted


def interrupt_client(client_dir, name, key):
    import http.client
    import runpy
    from unittest.mock import patch
    path = Path(client_dir).resolve()
    profile = json.loads((path / "server.json").read_text())
    if not path.is_relative_to(Path(tempfile.gettempdir()).resolve()) or profile["host"] != "127.0.0.1":
        raise ValueError("Choose a disposable loopback client kit.")
    def close_before_body(response, *args, **kwargs):
        assert response.status == 202, f"Expected the first request to be accepted, got {response.status}."
        response.close()
        raise ConnectionResetError("Test closed the accepted response before the client received its receipt.")
    script = path / "devicekit_remote.py"
    with patch.object(sys, "argv", [str(script), "run", name, "--request-id", key, "--no-wait"]), \
            patch.object(http.client.HTTPResponse, "read", close_before_body):
        runpy.run_path(str(script), run_name="__main__")


def run(home, reader=None, adb_port=5037):
    home = home.resolve()
    if not home.is_relative_to(Path(tempfile.gettempdir()).resolve()) or not home.parent.name.startswith("devicekit-host-release-"):
        raise ValueError("Use an isolated host release trial.")
    config = json.loads((home/"install.json").read_text())
    assert api(config["port"],"/_devicekit/status")["instance"] == config["instance"]
    launcher = home/"devicekit_host.py"
    policy = home/"data/template-gateway"
    examples = home / "releases" / config["current"]["release"] / "examples/template-packages"
    def install(slug, **bindings):
        def apply(action, body):
            url = "/api/automations/library/" + action
            preview = api(config["port"], url, body, timeout=45)
            return api(config["port"], url, {**body, "commit": True, "fingerprint": preview["fingerprint"]}, timeout=45)
        bundle = json.loads((examples / (slug + "-r1.devicekit.json")).read_text())
        item = apply("import-bundle", {"bundle": bundle})
        return apply("install", {"item": item["id"], **bindings})["automation_id"]
    def admin(*args, ok=True):
        result = subprocess.run([sys.executable, "-B", str(launcher), "remote", "--home", str(home), *args],
                                capture_output=True, text=True, timeout=60)
        if ok and result.returncode:
            raise AssertionError(result.stderr[-1800:])
        return result
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory(dir=home.parent) as tmp:
        client_dir = Path(tmp)
        env = {**os.environ, "LOCALAPPDATA":str(client_dir/"private")}
        def client(*args, ok=True):
            result = subprocess.run([sys.executable,"-B",str(client_dir/"devicekit_remote.py"), *args], env=env,
                                    cwd=client_dir, capture_output=True, text=True, timeout=75)
            if ok and result.returncode:
                raise AssertionError(result.stderr[-1000:])
            return result
        assert not json.loads(admin("status").stdout)["running"]
        if not policy.exists():
            admin("init","127.0.0.1","--port",str(port))
        stored = json.loads((policy/"policy.json").read_text())
        if (stored["host"] != "127.0.0.1" or set(stored["templates"]) - {"worker-check", "worker-group", "reader-check"} or
                set(stored["clients"]) - {"sample-pc"}):
            raise ValueError("Choose a test installation dedicated to the loopback client trial.")
        port = stored["port"]
        if "sample-pc" in stored["clients"]:
            admin("revoke","sample-pc")
        assert admin("start",ok=False).returncode
        with zipfile.ZipFile(policy/"DeviceKit-client.zip") as bundle:
            assert set(bundle.namelist()) == {"server.json","devicekit_remote.py"}
            bundle.extractall(client_dir)
        fingerprint = client("pair").stdout.split()[-1]
        if "worker-check" not in stored["templates"]:
            admin("approve","worker-check","worker-check","--device","worker-check")
        names = ["worker-check"]
        flow = install("worker-check")
        group = install("worker-group", child_bindings={"child-1": flow})
        def allow_package(name, workflow):
            if name in stored["templates"]:
                admin("remove", name)
            review = json.loads(admin("review-package", workflow).stdout)
            assert review["summary"]["actions"] and review["summary"]["packages_installed"]
            approval = json.loads(admin("approve-package", name, workflow, review["fingerprint"]).stdout)
            assert approval["approved"] == name
            names.append(name)
        allow_package("worker-group", group)
        if reader:
            assert re.fullmatch(r"emulator-\d+", reader)
            adb = Path(os.environ["ANDROID_HOME"]) / "platform-tools/adb.exe"
            def shell(*args):
                return subprocess.check_output([str(adb), "-P", str(adb_port), "-s", reader, "shell", *args],
                                               text=True, timeout=20).strip()
            assert shell("getprop", "ro.kernel.qemu") == "1"
            shell("input", "keyevent", "KEYCODE_WAKEUP")
            shell("wm", "dismiss-keyguard")
            smoke = install("reader-saved-smoke", inputs={"1.item_id": "field-notes"}, device=reader)
            binding = {"copy": smoke, "device": reader, "mode": "fixed"}
            library = "/api/automations/library/"
            review = api(config["port"], library+"phone-readiness", binding, timeout=45)
            assert review["readiness"]["ready"], review["readiness"]["blockers"]
            api(config["port"], library+"assign-phone", {**binding, "fingerprint": review["fingerprint"]}, timeout=45)
            allow_package("reader-check", smoke)
        admin("grant","sample-pc","127.0.0.1",fingerprint,*names,"--expires-in-hours","1")
        status = json.loads(admin("start").stdout)
        assert status == {"running":True,"host":"127.0.0.1","port":port}
        try:
            assert "worker-check" in client("list").stdout
            request = str(uuid.uuid4())
            accepted = discard_accepted_receipt(client_dir, client_dir / "private", "worker-check", request, config["port"])
            first = json.loads(client("run","worker-check","--request-id",request).stdout)
            assert first["status"] == "completed" and first["run_id"] == accepted, first
            repeat = json.loads(client("run","worker-check","--request-id",request).stdout)
            assert repeat["run_id"] == first["run_id"]
            assert json.loads(client("result",first["run_id"]).stdout)["result"] == first["result"]
            nested = json.loads(client("run", "worker-group").stdout)
            assert nested["status"] == "completed"
            local = api(config["port"], "/api/automations/runs/" + nested["run_id"])
            assert local["kind"] == "graph" and len(local["trigger"]["template_packages"]) == 2
            phone = None
            if reader:
                phone = json.loads(client("run", "reader-check").stdout)
                assert phone["result"] == "reader_item_saved", phone
                detail = api(config["port"], "/api/automations/runs/" + phone["run_id"])
                assert detail["step_results"][0]["result"]["save_taps"] == 0
            # The gateway is tied to this worker generation. A host stop closes its listener.
            subprocess.run([sys.executable,"-B",str(launcher),"stop","--home",str(home)],check=True,stdout=subprocess.DEVNULL)
            assert not json.loads(admin("status").stdout)["running"]
            subprocess.run([sys.executable,"-B",str(launcher),"start","--home",str(home)],check=True,stdout=subprocess.DEVNULL)
            assert not json.loads(admin("status").stdout)["running"]
            admin("start")
            assert json.loads(client("result",first["run_id"]).stdout)["status"] == "completed"
            admin("revoke","sample-pc")
            assert "401" in client("result",first["run_id"],ok=False).stderr
            return {"loopback_tls":True,"shipped_client":True,"run_id":first["run_id"],"idempotent":True,
                    "remote_graph": nested["run_id"], "assigned_reader": phone and phone["run_id"],
                    "lost_response_recovered":True,"restart_preserved_history":True,"revoked_result_denied":True}
        finally:
            admin("stop")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--discard-test-receipt"] and len(sys.argv) == 5:
        interrupt_client(*sys.argv[2:])
        raise SystemExit("The test client unexpectedly received the first receipt.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home",required=True,type=Path)
    parser.add_argument("--reader", help="Disposable emulator with the saved Reader sample")
    parser.add_argument("--adb-port", type=int, default=5037)
    args = parser.parse_args()
    print(json.dumps(run(args.home, args.reader, args.adb_port)))
