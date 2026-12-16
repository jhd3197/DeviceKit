"""Exercise a packaged host, a versioned workflow, driver updates and rollback in a temporary installation."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError

from devicekit_host import api


def receipt_driver(root, number):
    folder = root / ("receipt-driver-" + str(number))
    (folder / "backend").mkdir(parents=True, exist_ok=True)
    manifest = {"name":"devicekit-release-test", "display_name":"Release test receipt", "version":f"{number}.0.0",
                "category":"utility", "permissions":[], "entry_point":"routes:bp", "url_prefix":"/ext/devicekit-release-test",
                "config_schema":{"label":{"type":"string","label":"Test label"}}}
    (folder / "extension.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "backend/routes.py").write_text(
        "from flask import Blueprint, jsonify\nbp = Blueprint('receipt_driver', __name__)\n"
        "@bp.get('/receipt')\ndef receipt():\n    return jsonify(build=" + str(number) + ")\n", encoding="utf-8")
    return folder


def verify_rejected_build(home, candidate, port, flow):
    """A failed upgrade and a failed standalone restart both leave the serving build usable."""
    launcher = candidate / "devicekit_host.py"
    root = "/api/extensions/devicekit-release-test"
    receipt = "/api/ext/devicekit-release-test/receipt"
    serving = api(port, root)
    response = api(port, receipt)
    actual = json.loads((home / "install.json").read_text())["current"]
    broken = receipt_driver(home.parent, 3)
    # This test fixture has a valid manifest and an ordinary registration error.
    (broken / "backend/routes.py").write_text("from flask import Blueprint\n", encoding="utf-8")
    staged = api(port, "/api/extensions/install-local", {"path":str(broken)})
    pending = staged["driver_releases"]["pending"]
    assert api(port, receipt) == response
    failed = subprocess.run([sys.executable, "-B", str(launcher), "upgrade", "--home", str(home),
                             "--bundle", str(candidate / "DeviceKitHost.zip"), "--sha256",
                             (candidate / "DeviceKitHost.sha256").read_text().strip()],
                            cwd=home.parent, capture_output=True, timeout=360)
    assert failed.returncode and json.loads((home / "install.json").read_text())["current"] == actual
    assert b"devicekit-release-test" in failed.stderr and b"selected build" in failed.stderr, "Expected a driver preflight failure."
    current = api(port, root)
    assert current["status"] == "active" and current["sha256"] == serving["sha256"] and api(port, receipt) == response
    assert "pending" not in current["driver_releases"] and current["driver_releases"]["error"]
    recovered = wait_run(port, flow)
    # An older baseline may not expose the deferred-build retry endpoint yet.
    if current["driver_releases"].get("deferred"):
        api(port, root + "/builds/retry", {"installed":current["sha256"], "build":pending["sha256"]})
    else:
        api(port, "/api/extensions/install-local", {"path":str(broken)})
    command(launcher, home, "stop")
    command(launcher, home, "start")
    assert api(port, receipt) == response
    assert not api(port, root)["driver_releases"].get("pending")
    return {"upgrade_recovery":recovered, "restart_recovery":wait_run(port, flow)}


def command(launcher, home, name, *args):
    result = subprocess.run([sys.executable, "-B", str(launcher), name, "--home", str(home), *map(str, args)],
                            stdout=subprocess.PIPE, text=True, timeout=360, check=True, cwd=home.parent)
    return json.loads(result.stdout)


def wait_run(port, flow):
    queued = api(port, "/api/automations/" + flow + "/run", {})
    for _ in range(100):
        run = api(port, "/api/automations/runs/" + queued["id"])
        if run["status"] == "completed":
            return run["id"]
        if run["status"] not in {"queued", "running"}:
            raise AssertionError("Worker-check run failed.")
        time.sleep(0.2)
    raise AssertionError("Timed out on the installed worker.")


def verify_incompatible_rollback(home, candidate, port, flow, history):
    before = json.loads((home / "install.json").read_text())["current"]
    result = subprocess.run([sys.executable, "-B", str(candidate / "devicekit_host.py"), "rollback", "--home", str(home)],
                            cwd=home.parent, capture_output=True, text=True, timeout=360)
    assert result.returncode and "Scratch migration failed" in result.stderr
    assert json.loads((home / "install.json").read_text())["current"] == before
    assert api(port, "/_devicekit/status")["worker_ready"]
    assert api(port, "/api/ext/devicekit-release-test/receipt") == {"build":2}
    for run_id in history:
        assert api(port, "/api/automations/runs/" + run_id)["status"] == "completed"
    return {"version":before["version"], "schema_rollback_refused":True, "original_receipts":history,
            "same_workflow_after_refusal":wait_run(port, flow)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first", type=Path, required=True, help="Baseline distribution folder")
    parser.add_argument("--next", type=Path, required=True, help="Candidate distribution folder")
    parser.add_argument("--home", type=Path, help="Continue an existing disposable pairing test home")
    parser.add_argument("--keep-running", action="store_true")
    parser.add_argument("--expect-incompatible-rollback", action="store_true",
                        help="Exercise a baseline that cannot migrate a copy of the candidate database")
    args = parser.parse_args()
    if args.home:
        home = args.home.resolve()
        if (not home.is_relative_to(Path(tempfile.gettempdir()).resolve()) or
                not home.parent.name.startswith("devicekit-host-release-")):
            parser.error("Choose an isolated DeviceKit host release test directory.")
        home.parent.mkdir(parents=True, exist_ok=True)
    else:
        home = Path(tempfile.mkdtemp(prefix="devicekit-host-release-")) / "clean"
    first, candidate = args.first.resolve(), args.next.resolve()
    if not (home / "install.json").exists():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        command(first / "devicekit_host.py", home, "install", "--port", port, "--bundle", first / "DeviceKitHost.zip",
                "--sha256", (first / "DeviceKitHost.sha256").read_text().strip())
    launcher = home / "devicekit_host.py"
    current = json.loads((home / "install.json").read_text())
    port = current["port"]
    command(launcher, home, "start")
    driver = "/api/extensions/devicekit-release-test"
    receipt = "/api/ext/devicekit-release-test/receipt"
    try:
        version1 = receipt_driver(home.parent, 1)
        api(port, "/api/extensions/install-local", {"path": str(version1)})
        assert api(port, receipt) == {"build":1}
        from urllib.request import Request, urlopen
        def put(path, value):
            request = Request(f"http://127.0.0.1:{port}" + path, method="PUT", data=json.dumps(value).encode(),
                              headers={"Content-Type":"application/json"})
            with urlopen(request, timeout=5) as response:
                return json.load(response)
        put(driver + "/config", {"label":"preserve this setting"})
        bundle = json.loads((home / "releases" / current["current"]["release"] /
                             "examples/template-packages/worker-check-r1.devicekit.json").read_text())
        lib = "/api/automations/library/"
        def commit(route, data):
            preview = api(port, lib + route, data)
            return api(port, lib + route, {**data, "fingerprint":preview["fingerprint"], "commit":True})
        recipe = commit("import-bundle", {"bundle":bundle})
        flow = commit("install", {"item":recipe["id"]})["automation_id"]
        before = wait_run(port, flow)
        from host_bundle import file_digest
        candidate_cli = candidate / "devicekit_host.py"
        archive = candidate / "DeviceKitHost.zip"
        checksum = (candidate / "DeviceKitHost.sha256").read_text().strip()
        assert file_digest(archive) == checksum
        check = command(candidate_cli, home, "check-update", "--bundle", archive, "--sha256", checksum)
        assert check["changed"]
        switched = command(candidate_cli, home, "upgrade", "--bundle", archive, "--sha256", checksum)
        assert switched["worker_ready"] and switched["rollback_available"]
        assert api(port, receipt) == {"build":1}
        version2 = receipt_driver(home.parent, 2)
        stage = api(port, "/api/extensions/install-local", {"path":str(version2)})
        assert stage["version"] == "1.0.0" and stage["driver_releases"]["pending"]["version"] == "2.0.0"
        assert api(port, receipt) == {"build":1}
        command(launcher, home, "stop")
        command(launcher, home, "start")
        active = api(port, driver)
        assert active["version"] == "2.0.0" and api(port, receipt) == {"build":2}
        after = wait_run(port, flow)
        if args.expect_incompatible_rollback:
            proof = verify_incompatible_rollback(home, candidate, port, flow, [before, after])
            print(json.dumps({"workflow":flow, **proof}))
            return
        restored = command(candidate_cli, home, "rollback")
        assert restored["version"] == current["current"]["version"] and restored["worker_ready"]
        assert api(port, receipt) == {"build":1}
        assert api(port, driver + "/config")["config"]["label"] == "preserve this setting"
        for run in (before, after):
            assert api(port, "/api/automations/runs/" + run)["status"] == "completed"
        final = wait_run(port, flow)
        # The HTML entry and deep links use the same installed API, including direct refresh.
        for path in ("/", "/index.html", "/automations/" + flow):
            with urlopen(f"http://127.0.0.1:{port}" + path, timeout=5) as response:
                assert b'name="devicekit-api" content="/api"' in response.read()
        for headers in ({"Origin":"https://example.invalid"}, {"Host":"example.invalid"}):
            try:
                api(port, "/_devicekit/status", headers=headers)
            except HTTPError as exc:
                assert exc.code == 403
            else:
                raise AssertionError("Host accepted a foreign origin.")
        recovery = verify_rejected_build(home, candidate, port, flow)
        print(json.dumps({"workflow":flow, "before":before, "updated":after, "restored":final, **recovery,
                          "driver_versions":["1.0.0","2.0.0","1.0.0"], "history_preserved":True}))
    finally:
        if not args.keep_running:
            command(launcher, home, "stop")


if __name__ == "__main__":
    main()
