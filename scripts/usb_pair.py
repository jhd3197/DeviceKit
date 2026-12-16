"""A temporary USB-only bridge for Android installation enrollment and a signed heartbeat."""
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError

MAX_BODY = 8192


class PairSession:
    def __init__(self, port, serial, request):
        self.port = port
        self.serial = serial
        self.api = request
        self.token = secrets.token_hex(32)
        self.expires = time.monotonic() + 180
        self.pending = None
        self.device = None
        self.registered = False
        self.complete = threading.Event()
        self.failure = None
        self.prompt = threading.Event()
        self.lock = threading.Lock()

    def claim(self, code):
        with self.lock:
            if not self.pending or time.monotonic() >= self.expires:
                raise ValueError("The pairing window expired.")
            if not hmac.compare_digest(code.strip().upper(), self.pending["code"]):
                raise ValueError("The code does not match this USB session.")
            response = self.api(self.port, "/api/agent-devices/claim", {"code": self.pending["code"]})
            if response.get("device_id") != self.device or not response.get("enrolled"):
                raise ValueError("The host did not confirm this installation.")

    def dispatch(self, method, path, data, headers):
        with self.lock:
            if time.monotonic() >= self.expires or self.complete.is_set():
                raise ValueError("Pairing session closed.")
            endpoint = "/agent-device/"
            prefix = "/" + self.token + endpoint
            if not path.startswith(prefix) or not isinstance(data, dict):
                raise ValueError("Unknown pairing route.")
            route = path[len(prefix):]
            if method == "GET" and self.pending and route == "enroll/" + self.pending["pairing_id"]:
                return self.api(self.port, "/api" + endpoint + route)
            if method != "POST":
                raise ValueError("Unexpected pairing request.")
            if route in {"enroll", "register"}:
                identity = data.get("installation_id")
                if (not isinstance(identity, str) or not re.fullmatch(
                        r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", identity)):
                    raise ValueError("Pairing requires an installation identity.")
                device = "agent-" + identity
                if self.device and device != self.device:
                    raise ValueError("Another installation used this pairing session.")
                self.device = device
                model = {k: data[k] for k in ("installation_id", "manufacturer", "model") if k in data}
                if any(not isinstance(v, str) or not v.isprintable() or len(v) > 100 for v in model.values()):
                    raise ValueError("Invalid installation information.")
                model["serial"] = self.serial
                if route == "enroll":
                    if self.pending:
                        raise ValueError("An enrollment is already pending.")
                    pending = self.api(self.port, "/api" + endpoint + route, model)
                    if pending["device_id"] != device:
                        raise ValueError("Host returned another installation.")
                    self.pending = pending
                    self.prompt.set()
                    return pending
            elif route != "heartbeat" or not self.registered or data.get("device_id") != self.device:
                raise ValueError("Unknown pairing operation.")
            signed = {name: headers.get(name, "") for name in ("X-Agent-Signature", "X-Agent-Timestamp", "X-Agent-Nonce")}
            if not all(signed.values()):
                raise ValueError("A signed request is required.")
            try:
                result = self.api(self.port, "/api" + endpoint + route,
                                  model if route == "register" else {"device_id": self.device}, signed)
            except HTTPError as exc:
                reason = json.loads(exc.read(MAX_BODY)).get("error") if exc.code == 401 else None
                if reason == "timestamp outside window":
                    self.failure = "The phone and host clocks differ. Enable automatic time on both and check the existing pairing again."
                    self.prompt.set()
                    self.complete.set()
                raise
            if route == "register":
                self.registered = result.get("device_id") == self.device
                return result
            if result.get("status") == "ok":
                self.complete.set()
                self.prompt.set()
            return result


class PairHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Pairing URLs and enrollment receipts are private.

    def record(self):
        self.connection.settimeout(5)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 <= length <= MAX_BODY or self.headers.get("Transfer-Encoding") or self.headers.get("Origin"):
                raise ValueError("Invalid pairing request.")
            data = json.loads(self.rfile.read(length)) if length else {}
            result = self.server.session.dispatch(self.command, self.path, data, self.headers)
            body = json.dumps(result).encode()
            status = 200
        except (ValueError, OSError, KeyError, TypeError):
            body = b'{"error":"Pairing request refused."}'
            status = 403
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    do_GET = record
    do_POST = record


def adb_executable(bundled=None):
    found = shutil.which("adb")
    if found:
        return found
    suffix = "adb.exe" if os.name == "nt" else "adb"
    roots = [Path(os.environ[key]) for key in ("ANDROID_HOME","ANDROID_SDK_ROOT") if os.environ.get(key)]
    if os.getenv("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"])/"Android"/"Sdk")
    for root in roots:
        candidate = root/"platform-tools"/suffix
        if root.is_absolute() and candidate.is_file():
            return str(candidate)
    if bundled is not None and bundled.is_absolute() and bundled.is_file():
        return str(bundled)
    raise ValueError("Install Android SDK Platform-Tools or use the Windows release with its bundled Android tools.")


def pairing_activity_open(run, response):
    if "Status: ok" in response:
        return True
    if "Status: timeout" not in response:
        return False
    # Android can time out waiting for the draw even after the requested activity resumed.
    # The fresh bridge session and the signed heartbeat still verify this specific launch.
    activities = run("shell", "dumpsys", "activity", "activities")
    return any(re.search(r"\b(?:topResumedActivity|mResumedActivity)\s*[:=].*?"
                         r"\bcom\.devicekit\.agent/\.UsbPairActivity(?=[\s}])", line)
               for line in activities.splitlines())


def pair(port, serial, apk=None, *, read_code=input, bundled_adb=None):
    from devicekit_host import api
    adb = adb_executable(bundled_adb)
    connected = subprocess.check_output([adb, "devices"], text=True, timeout=10)
    authorized = [line.split("\t")[0] for line in connected.splitlines() if line.endswith("\tdevice")]
    if not serial and len(authorized) == 1:
        serial = authorized[0]
    if serial not in authorized or not re.fullmatch(r"[a-zA-Z0-9_.:-]+", serial):
        raise ValueError("Select an authorized Android device with --device SERIAL.")
    def run(*args):
        return subprocess.check_output([adb, "-s", serial, *args], text=True, timeout=90).strip()

    if apk is not None:
        if not apk.is_file():
            raise ValueError("This release does not contain the full Android agent.")
        if "Success" not in run("install", "-r", str(apk)):
            raise ValueError("Android did not install the bundled DeviceKit agent.")
    session = PairSession(port, serial, api)
    with ThreadingHTTPServer(("127.0.0.1", 0), PairHandler) as bridge:
        bridge.session = session
        destination = "tcp:" + str(bridge.server_port)
        phone_port = run("reverse", "--no-rebind", "tcp:0", destination)
        if not phone_port.isdecimal() or not 0 < int(phone_port) <= 65535:
            raise ValueError("ADB did not allocate a temporary device port.")
        thread = threading.Thread(target=bridge.serve_forever, daemon=True)
        thread.start()
        try:
            response = run("shell", "am", "start", "-W", "--activity-clear-top", "--activity-single-top",
                           "-n", "com.devicekit.agent/.UsbPairActivity",
                           "--ei", "port", phone_port, "--es", "session", session.token)
            if not pairing_activity_open(run, response):
                if "Status: timeout" in response:
                    raise ValueError("Android timed out opening the pairing screen. Unlock the selected phone and try pairing again.")
                raise ValueError("Open the full Android pairing activity. Use --install-agent to install the bundled app.")
            print("On the selected phone, tap Show pairing code or Check connection.", file=sys.stderr, flush=True)
            if not session.prompt.wait(max(0, session.expires - time.monotonic())):
                raise ValueError("Timed out waiting for the phone.")
            if session.failure:
                raise ValueError(session.failure)
            if session.pending:
                answer = queue.Queue(maxsize=1)
                def ask():
                    try:
                        answer.put(read_code("Code on the selected phone: "))
                    except (EOFError, OSError):
                        answer.put("")
                threading.Thread(target=ask, daemon=True).start()
                try:
                    session.claim(answer.get(timeout=max(0, session.expires - time.monotonic())))
                except queue.Empty:
                    raise ValueError("The pairing code expired.") from None
            if not session.complete.wait(max(0, session.expires - time.monotonic())):
                raise ValueError("The host did not receive a signed heartbeat.")
            if session.failure:
                raise ValueError(session.failure)
            return {"status": "paired", "device_id": session.device, "signed_heartbeat": True}
        finally:
            bridge.shutdown()
            thread.join()
            mapping = ["tcp:" + phone_port, destination]
            if any(line.split()[-2:] == mapping for line in run("reverse", "--list").splitlines()):
                run("reverse", "--remove", mapping[0])
