"""Portable client for the DeviceKit template API. Python 3.10+, standard library only."""
# MIT License
# Copyright (c) 2026 Juan Denis
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
import argparse
import base64
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import sys
import tempfile
import time
import uuid


def state_dir():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / ".devicekit-remote"


def windows_protect(value, host, *, decrypt=False):
    """Use the current Windows user's DPAPI key and bind this file to the reviewed host."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    def blob(buffer):
        return Blob(ctypes.sizeof(buffer) - 1, ctypes.cast(buffer, ctypes.c_void_p))

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    pointer = ctypes.POINTER(Blob)
    operation.argtypes = [pointer, ctypes.c_void_p, pointer, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, pointer]
    operation.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p
    source = ctypes.create_string_buffer(value)
    context = ctypes.create_string_buffer(("DeviceKit remote client v1/" + host).encode("utf-8"))
    output = Blob()
    try:
        if not operation(ctypes.byref(blob(source)), None, ctypes.byref(blob(context)), None, None, 1, ctypes.byref(output)):
            raise ValueError("Windows could not unlock or protect this pairing. Use the Windows account that paired this PC.")
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.memset(source, 0, ctypes.sizeof(source))
        if output.data:
            ctypes.memset(output.data, 0, output.size)
            free(output.data)


def save_credential(path, token, host, *, migrate=False):
    content = token.encode("ascii")
    if os.name == "nt":
        content = b"dpapi1:" + base64.b64encode(windows_protect(content, host))
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".pairing-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if migrate:
            os.replace(name, path)
        else:
            try:
                if os.name == "nt":
                    os.rename(name, path)
                else:
                    os.link(name, path)
            except FileExistsError:
                pass  # Another pairing request already published a complete credential.
    finally:
        Path(name).unlink(missing_ok=True)


def credential(host, create=False):
    directory = state_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{host}.key"
    if create and not path.exists():
        save_credential(path, secrets.token_hex(32), host)
    if not path.exists():
        raise ValueError("Run pair on this PC first.")
    if path.stat().st_size > 8192:
        raise ValueError("Invalid local credential.")
    stored = path.read_text(encoding="ascii")
    protected = stored.startswith("dpapi1:")
    if protected:
        if os.name != "nt":
            raise ValueError("Open this pairing with the Windows account that created it.")
        token = windows_protect(base64.b64decode(stored[7:], validate=True), host, decrypt=True).decode("ascii")
    else:
        token = stored
    if not re.fullmatch("[0-9a-f]{64}", token):
        raise ValueError("Invalid local credential.")
    if os.name == "nt" and not protected:
        save_credential(path, token, host, migrate=True)
    return token


def connection(profile):
    # Only trust the host certificate delivered in the kit. Never use a proxy,
    # follow redirects or send a credential before TLS verifies the peer.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=profile["certificate"])
    return http.client.HTTPSConnection(profile["host"], profile["port"], timeout=12, context=ctx)


def local_address(host, port):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((host, port))  # OS routing decision without sending a datagram.
        return sock.getsockname()[0]


def lan_address(value):
    address = ipaddress.IPv4Address(value)
    return str(address) == "127.0.0.1" or any(address in ipaddress.IPv4Network(network)
        for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def verify_connection(conn, profile):
    conn.connect()
    source = conn.sock.getsockname()[0]
    if not lan_address(source):
        raise ValueError(f"The connection uses {source}. Allow the trusted LAN through the VPN and retry.")
    expected = ssl.PEM_cert_to_DER_cert(profile["certificate"])
    if conn.sock.getpeercert(binary_form=True) != expected:
        raise ssl.SSLCertVerificationError("The host certificate differs from the one in this client kit.")


def request(profile, token, method, path, key=None):
    conn = connection(profile)
    headers = {"Authorization": f"Bearer {token}"}
    if key:
        headers["Idempotency-Key"] = key
    try:
        verify_connection(conn, profile)
        conn.request(method, path, headers=headers)
        reply = conn.getresponse()
        if reply.status not in (200, 202):
            try:
                code = json.loads(reply.read(4096)).get("error")
            except (ValueError, AttributeError):
                code = None
            detail = {401: "Check this PC's pairing and LAN address.",
                      404: "Template or result not granted.",
                      409: "Request ID already used for a different approval.",
                      429: "Phone busy or rate limited. Retry with the same request ID.",
                      503: "Check the host, extension and job worker."}
            approved_errors = {"approval_changed": "The host operator must review the changed template.",
                               "daily_sender_window": "The daily sender has this time reserved.",
                               "admission_paused": "The host operator has paused new runs."}
            message = approved_errors.get(code) if isinstance(code, str) else None
            raise ValueError(f"HTTP {reply.status}. {message or detail.get(reply.status, 'Request rejected.')}")
        return json.loads(reply.read(65536))
    finally:
        conn.close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", type=Path, default=Path(__file__).with_name("server.json"))
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("pair", help="Show the local IP and credential hash for the host")
    sub.add_parser("doctor", help="Check the private route and gateway certificate without using a credential")
    sub.add_parser("list", help="Show only templates approved for this PC")
    run = sub.add_parser("run")
    run.add_argument("template")
    run.add_argument("--request-id", type=uuid.UUID)
    run.add_argument("--no-wait", action="store_true")
    result = sub.add_parser("result")
    result.add_argument("run_id", type=uuid.UUID)
    args = p.parse_args(argv)
    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    host = str(ipaddress.IPv4Address(profile["host"]))
    if not lan_address(host) or type(profile.get("port")) is not int or not 1 <= profile["port"] <= 65535:
        raise ValueError("Use a client kit for the host's private IPv4 address and gateway port.")
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(profile["certificate"])).hexdigest()
    if args.action in {"doctor", "pair"}:
        local = local_address(host, profile["port"])
        if not lan_address(local):
            raise ValueError(f"The route to {host} uses {local}. Allow the trusted LAN through the VPN and retry.")
    if args.action == "doctor":
        report = {"host":host, "port":profile["port"], "local_ip":local, "tls_verified":False}
        conn = connection(profile)
        try:
            verify_connection(conn, profile)
            report["tls_verified"] = True
        except ssl.SSLError:
            report["guidance"] = "Verify both clocks and obtain the current public client kit from the host."
        except OSError:
            report["guidance"] = "Check that the host started the gateway and the private route permits the chosen port."
        finally:
            conn.close()
        print(json.dumps(report, indent=2))
        return int(not report["tls_verified"])
    token = credential(f"{host}-{pin}", create=args.action == "pair")
    if args.action == "pair":
        print("Local IP:", local)
        print("Pairing hash:", hashlib.sha256(token.encode()).hexdigest())
        return 0
    if args.action == "list":
        data = request(profile, token, "GET", "/v1/templates")
    elif args.action == "result":
        data = request(profile, token, "GET", f"/v1/runs/{args.run_id}")
    else:
        if not re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", args.template):
            raise ValueError("Invalid template name.")
        key = str(args.request_id or uuid.uuid4())
        print(f"Retry this request with --request-id {key}", file=sys.stderr, flush=True)
        data = request(profile, token, "POST", f"/v1/templates/{args.template}/runs", key)
        print(f"Run ID: {data['run_id']}", file=sys.stderr, flush=True)
        deadline = time.monotonic() + 180
        while not args.no_wait and data["status"] in ("queued", "running"):
            if time.monotonic() > deadline:
                raise ValueError(f"Still pending. Check with result {data['run_id']}")
            time.sleep(2)
            data = request(profile, token, "GET", f"/v1/runs/{data['run_id']}")
    print(json.dumps(data, indent=2))
    return int(data.get("status") in ("failed", "cancelled", "blocked"))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, http.client.HTTPException) as exc:
        sys.exit(str(exc))
