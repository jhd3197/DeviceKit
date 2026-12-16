"""Launch the extracted Windows release from a fresh user-local home and open its first receipt."""
import argparse
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import zipfile


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_bridge(release, directory):
    from host_bundle import verify_archive
    package = release / "DeviceKitHost.zip"
    manifest = verify_archive(package, expected=(release / "DeviceKitHost.sha256").read_text().strip())
    wheels = [name for name in manifest["files"] if name.startswith("wheels/adbutils-") and name.endswith(".whl")]
    if len(wheels) != 1:
        raise ValueError("The Windows download must include one adbutils wheel.")
    with zipfile.ZipFile(package) as host, zipfile.ZipFile(io.BytesIO(host.read(wheels[0]))) as wheel:
        for name in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll"):
            (directory / name).write_bytes(wheel.read("adbutils/binaries/" + name))
    return str(directory / "adb.exe")


def first_open(release):
    from devicekit_host import api
    if os.name != "nt" or not (release/"runtime/python.exe").is_file():
        raise ValueError("Choose the extracted Windows distribution with its Python runtime.")
    with tempfile.TemporaryDirectory(prefix="DeviceKit first open ") as folder:
        root = Path(folder)
        adb = test_bridge(release, root)
        local = root/"Local AppData"
        local.mkdir()
        home = local/"DeviceKitHost"
        captured = root/"browser-url.txt"
        port = free_port()
        adb_port = str(free_port())
        server_env = {**os.environ, "ANDROID_ADB_SERVER_PORT":adb_port,"ADB_LOCAL_TRANSPORT_MAX_PORT":"5549",
                      "ANDROID_USER_HOME":str(root / "android-profile")}
        bridge = [adb,"-P",adb_port]
        env = {**server_env, "LOCALAPPDATA":str(local), "PATH":str(Path(os.environ["SYSTEMROOT"])/"System32"),
               "BROWSER":f'"{(release/"runtime/pythonw.exe").as_posix()}" -I -B "{Path(__file__).resolve().as_posix()}" --capture "{captured.as_posix()}" %s'}
        for name in ("ANDROID_HOME","ANDROID_SDK_ROOT","ADBUTILS_ADB_PATH","PYTHONPATH"):
            env.pop(name,None)
        subprocess.run([*bridge,"--one-device","devicekit-test-no-usb","start-server"],env=server_env,check=True)
        try:
            assert subprocess.check_output([*bridge,"devices"],env=server_env,text=True).strip() == "List of devices attached"
            started = time.monotonic()
            result = subprocess.run([str(release/"DeviceKit.exe"),"--port",str(port)],env=env,cwd=root,
                                    capture_output=True,text=True,timeout=420)
            if result.returncode:
                raise AssertionError(result.stderr[-1400:])
            elapsed = round(time.monotonic()-started, 2)
            receipt = json.loads((home/"data/worker-check.json").read_text())
            assert captured.read_text() == receipt["url"] == f"http://127.0.0.1:{port}/automations/runs/{receipt['run_id']}"
            saved = api(port,"/api/automations/runs/"+receipt["run_id"])
            assert saved["status"] == "completed" and not saved["trigger"].get("effects")
            installed_version = json.loads((home/"install.json").read_text())["current"]["version"]
            assert api(port, "/api/health")["version"] == installed_version
            # An ordinary second double-click opens the dashboard on the same host.
            first_pid = api(port, "/_devicekit/status")["pid"]
            receipt_url = captured.read_text()
            subprocess.run([str(release/"DeviceKit.exe")], env=env, cwd=root, check=True, timeout=30)
            assert captured.read_text() == f"http://127.0.0.1:{port}/"
            assert api(port, "/_devicekit/status")["pid"] == first_pid
            subprocess.run(["node",str(Path(__file__).with_name("host-browser.cjs")),str(home),receipt_url,"--fresh-settings"],
                           check=True,timeout=100)
            return {"version":installed_version,"first_run":receipt["run_id"],"reused_host":True,
                    "seconds_to_receipt":elapsed,"system_python":False,"system_adb":False,"phones":0,
                    "opened_in_chrome":True}
        finally:
            if (home/"install.json").is_file():
                subprocess.run([str(home/"DeviceKit.cmd"),"stop"],env=env,cwd=root,check=True,timeout=90)
            subprocess.run([*bridge,"kill-server"],env=server_env,timeout=15,check=True)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--capture":
        Path(sys.argv[2]).write_text(sys.argv[3],encoding="utf-8")
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--release",type=Path,required=True)
        print(json.dumps(first_open(parser.parse_args().release.resolve()),indent=2))
