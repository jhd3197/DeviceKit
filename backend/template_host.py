"""Local administration and HTTPS listener for approved DeviceKit templates."""
import argparse
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import tempfile
import time
import uuid
import zipfile
import template_policy
from template_policy import save

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parent.parent
HOME = template_policy.directory()
PORT = 7320  # 7318 is the dashboard's Vite port (and may proxy the admin API).


def private_ip(value):
    addr = ipaddress.IPv4Address(value)
    if str(addr) != "127.0.0.1" and not any(
        addr in ipaddress.ip_network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise ValueError("Use an exact LAN IPv4 address, or 127.0.0.1 for local tests.")
    return str(addr)


def gateway_port(value):
    if isinstance(value, bool) or not str(value).isascii() or not str(value).isdecimal() or not 1 <= int(value) <= 65535:
        raise ValueError("Choose a TCP port from 1 to 65535.")
    return int(value)


def server_identity(directory, host, label, lifetime):
    """Create a TLS identity for one explicit host address in a caller-owned private directory."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, label)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=10)).not_valid_after(now + lifetime)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host))]), False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    fd = os.open(directory / "server.key", os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    (directory / "server.pem").write_bytes(pem)
    return cert.fingerprint(hashes.SHA256()).hex()


def initialize(directory, host, port=PORT):
    host = private_ip(host)
    port = gateway_port(port)
    directory.mkdir(mode=0o700, exist_ok=False)
    server_identity(directory, host, "DeviceKit template API", timedelta(days=365))
    save(directory / "policy.json", {"host": host, "port":port, "templates": {}, "clients": {}})
    return public_kit(directory, host, port)


def public_kit(directory, host, port=PORT):
    """Refresh public client files without rotating the host's identity or grants."""
    pem = (directory / "server.pem").read_bytes()
    kit = directory / "DeviceKit-client.zip"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        stage = Path(tmp) / kit.name
        with zipfile.ZipFile(stage, "x") as z:
            z.writestr("server.json", json.dumps({"host": private_ip(host), "port": gateway_port(port), "certificate": pem.decode()}))
            z.write(ROOT / "scripts/devicekit_remote.py", "devicekit_remote.py")
        os.replace(stage, kit)
    return kit


def slug(value):
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", value):
        raise ValueError("Use a lowercase name with digits or hyphens.")
    return value


def gateway_config(directory, policy, service_port, require_service, *, runtime=None):
    import uvicorn
    from devicekit.template_api import make_app
    host, port = private_ip(policy["host"]), gateway_port(policy.get("port", PORT))
    if service_port == port:
        raise ValueError("Choose a gateway port different from the dashboard port.")
    if not any(template_policy.current_client(client, time.time()) and
               set(client.get("templates", ())).intersection(policy["templates"])
               for client in policy["clients"].values()):
        raise ValueError("Grant at least one client before opening the listener.")
    return uvicorn.Config(make_app(directory / "policy.json", require_service, runtime=runtime), host=host, port=port,
                          ssl_keyfile=str(directory / "server.key"), ssl_certfile=str(directory / "server.pem"),
                          ssl_version=ssl.PROTOCOL_TLS_SERVER, proxy_headers=False, access_log=False,
                          server_header=False, limit_concurrency=24, workers=1, ws="none", lifespan="off")


def reviewed_copy(automation_id, expected):
    """The browser cannot write policy. Re-read and compare on the host instead."""
    from devicekit.db import session_scope
    from devicekit.models import Automation
    from devicekit.services.template_catalog import fingerprint
    with session_scope() as s:
        row = s.get(Automation, str(automation_id))
        if row is None:
            raise ValueError("Installed automation not found.")
        doc = row.to_dict()
    if doc.get("template_source") or doc.get("phone_assignment"):
        raise ValueError("Private library installations are local only.")
    if fingerprint(doc) != expected:
        raise ValueError("Installed automation has changed. Review it before approving.")
    return {k: v for k, v in doc.items() if k not in ("id", "created_at", "updated_at", "template_source", "phone_assignment")}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dir", default=HOME, type=Path)
    sub = p.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init")
    init.add_argument("host", type=private_ip)
    init.add_argument("--port", type=gateway_port, default=PORT)
    sub.add_parser("kit", help="Refresh the public kit using the existing host certificate.")
    approve = sub.add_parser("approve")
    approve.add_argument("name", type=slug)
    approve.add_argument("file", type=Path)
    approve.add_argument("--device", help="Default for WhatsApp templates is the configured serial.")
    installed = sub.add_parser("approve-installed", help="Approve the exact copy reviewed in Automations.")
    installed.add_argument("name", type=slug)
    installed.add_argument("automation_id", type=uuid.UUID)
    installed.add_argument("fingerprint")
    installed.add_argument("--device")
    grant = sub.add_parser("grant")
    grant.add_argument("client", type=slug)
    grant.add_argument("ip", type=private_ip)
    grant.add_argument("pairing_hash")
    grant.add_argument("templates", nargs="+", type=slug)
    grant.add_argument("--expires-in-hours", type=int, help="Expire this PC's grant after a positive number of hours.")
    sub.add_parser("revoke").add_argument("client", type=slug)
    sub.add_parser("remove").add_argument("name", type=slug)
    sub.add_parser("serve")
    args = p.parse_args()
    directory = args.dir.resolve()
    policy_path = directory / "policy.json"
    if args.action == "init":
        print("Transfer only this public client kit via a trusted channel:")
        print(initialize(directory, args.host, args.port))
        return

    policy = template_policy.read(policy_path)
    expected = template_policy.fingerprint(policy)
    if args.action == "kit":
        print(public_kit(directory, policy["host"], policy.get("port", PORT)))
        return
    clients = policy["clients"]
    templates = policy["templates"]
    if args.action in ("approve", "approve-installed"):
        from devicekit.template_api import approval
        if args.name in templates:
            raise ValueError("Remove the old approval and re-grant it, or use a new name.")
        doc = (reviewed_copy(args.automation_id, args.fingerprint)
               if args.action == "approve-installed" else json.loads(args.file.read_text(encoding="utf-8")))
        templates[args.name] = approval(args.name, doc, args.device)
    elif args.action == "grant":
        if not re.fullmatch("[a-f0-9]{64}", args.pairing_hash):
            raise ValueError("Use the pairing hash printed by the other PC.")
        if any(t not in templates for t in args.templates):
            raise ValueError("Approve every template locally before granting access.")
        if any(c["hash"] == args.pairing_hash and n != args.client for n, c in clients.items()):
            raise ValueError("This credential already has a client name.")
        old = clients.get(args.client)
        if old and old["hash"] != args.pairing_hash:
            raise ValueError("Revoke the old client before replacing its credential.")
        expires = (old or {}).get("expires_at")
        if args.expires_in_hours is not None:
            if not 1 <= args.expires_in_hours <= 24 * 366:
                raise ValueError("Choose a grant lifetime of 1 to 8784 hours.")
            expires = (datetime.now(timezone.utc) + timedelta(hours=args.expires_in_hours)).timestamp()
        clients[args.client] = {"id": old["id"] if old else str(uuid.uuid4()), "ip": args.ip,
                                "hash": args.pairing_hash, "templates": sorted(set(args.templates))}
        if expires is not None:
            clients[args.client]["expires_at"] = expires
    elif args.action == "revoke":
        del clients[args.client]
    elif args.action == "remove":
        del templates[args.name]
        for c in clients.values():
            if args.name in c["templates"]:
                c["templates"].remove(args.name)
    else:
        import uvicorn
        from config import API_PORT
        if os.environ.get("DEVICEKIT_SERVICE_HOST", "127.0.0.1") != "127.0.0.1":
            raise ValueError("Keep the main service on 127.0.0.1 and on a different port.")
        def require_service():
            # Reject new work while the consumer's service is offline. Past results
            # and request-ID lookups remain available during an outage.
            with socket.create_connection(("127.0.0.1", API_PORT), timeout=1):
                pass

        uvicorn.Server(gateway_config(directory, policy, API_PORT, require_service)).run()
        return
    subject = args.client if args.action in ("grant", "revoke") else args.name
    template_policy.commit(policy_path, expected, policy, args.action, subject, "Host CLI")
    print("Saved local approvals. Changes apply on the next request.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as exc:
        raise SystemExit(str(exc))
