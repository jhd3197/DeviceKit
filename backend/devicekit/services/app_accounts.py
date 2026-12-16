"""Verify a named app account using the owned Reader app's local, read-only provider."""
import hashlib
import hmac
import json
import re
import secrets
import uuid

from devicekit.db import session_scope
from devicekit.models.automation import AppAccount, Automation
from devicekit.services import phone_operations, phone_readiness
from devicekit.services.run_reviews import owner_scope
from devicekit.services.template_catalog import ReviewChanged

READER = "org.devicekit.reader"
ROLE = "reader-profile"


def portable_role(doc):
    role = doc.get("account_role")
    if (doc.get("phone_assignment") or {}).get("app_account"):
        role = ROLE
    if role is not None and role != ROLE:
        raise ValueError("Choose the supported Reader profile role.")
    return role


def require_role(doc):
    if doc.get("account_role") is None:
        return
    binding = doc.get("phone_assignment") or {}
    account = binding.get("app_account") or {}
    if doc["account_role"] != ROLE or binding.get("android_user") is None or account.get("package") != READER or not account.get("id"):
        raise ReviewChanged("Assign a phone and bind its active Reader profile before running this workflow.")
MARKER = re.compile(r"Result: Bundle\[\{account=([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})\}\]")


class AccountChanged(ValueError):
    pass


def read_marker(client, device, connection, user):
    if not connection or type(user) is not int or user < 0 or not re.fullmatch(r"[0-9]+", str(connection[1])):
        raise AccountChanged("Confirm the connected phone and Android profile.")
    raw = client.run_adb_command(["-t", str(connection[1]), "shell", "content", "call", "--user", str(user),
                                 "--uri", "content://org.devicekit.reader.account", "--method", "current"])
    result = MARKER.fullmatch(raw.strip())
    if not result or client.screen_connection(device) != connection:
        raise AccountChanged("Reader could not confirm its active account. Open Reader v3 and select the intended profile.")
    return result[1]


def _proof(salt, marker):
    return hmac.new(bytes.fromhex(salt), marker.encode("ascii"), hashlib.sha256).hexdigest()


def _matches(row, binding, marker):
    return (row.package == READER and row.phone_identity == binding["identity"]
            and row.user_serial == binding["user_serial"] and hmac.compare_digest(row.proof, _proof(row.salt, marker)))


def choices(session, scope):
    return [{"id": key, "name": name} for key, name in session.query(AppAccount.id, AppAccount.name)
            .filter_by(owner_scope=scope, package=READER).order_by(AppAccount.name)]


def linked_account(session, scope, link, account_id):
    if not isinstance(account_id, str) or len(account_id) != 36:
        raise ValueError("Choose a named Reader profile for this linked installation.")
    account = session.query(AppAccount).filter_by(id=account_id, owner_scope=scope, package=READER,
                phone_identity=link.identity, user_serial=link.user_serial).one_or_none()
    if not account:
        raise ValueError("Choose a Reader profile bound to the same phone and Android user.")
    return account


def active_on_phone(session, scope, identity, user_serial, marker):
    accounts = session.query(AppAccount).filter_by(owner_scope=scope, package=READER,
                            phone_identity=identity, user_serial=user_serial)
    return frozenset(row.id for row in accounts if hmac.compare_digest(row.proof, _proof(row.salt, marker)))


def active_on_link(session, scope, link, marker):
    return active_on_phone(session, scope, link.identity, link.user_serial, marker)


def verify(client, binding, connection, scope):
    account = binding.get("app_account")
    if not account:
        return None
    marker = read_marker(client, binding["device"], connection, binding.get("android_user"))
    with session_scope() as s:
        row = s.get(AppAccount, account["id"])
        if (not row or row.owner_scope != scope or not _matches(row, binding, marker)
                or connection[0] != binding["identity"]):
            raise AccountChanged("Reader is using a different account. Switch to the reviewed profile.")
    return marker


def guard_proof(client, binding, connection, scope):
    marker = verify(client, binding, connection, scope)
    nonce = secrets.token_hex(16)
    proof = hashlib.sha256((nonce + " " + marker).encode("ascii")).hexdigest()
    return nonce, proof


def guard_args(client, binding, connection, scope):
    nonce, proof = guard_proof(client, binding, connection, scope)
    return ["--es", "account_nonce", nonce, "--es", "account_proof", proof]


def configure(client, workspace, data):
    mode = data.get("mode")
    if mode not in ("inspect", "bind", "clear"):
        raise ValueError("Choose an account operation.")
    workflow_id = data.get("copy")
    doc = client.get_automation(workflow_id)
    if not doc or doc["workspace_id"] != workspace:
        raise LookupError("Unknown workflow in this workspace.")
    binding = doc.get("phone_assignment") or {}
    if binding.get("android_user") is None:
        raise ValueError("Save a phone and Android profile assignment first.")
    scope = owner_scope(workspace)
    if mode != "clear":
        name = data.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.strip().isprintable():
            raise ValueError("Choose a local account name of up to 80 characters.")
        name = name.strip()
        device = binding["device"]
        connection = client.screen_connection(device)
        if not connection or connection[0] != binding["identity"]:
            raise AccountChanged("Reconnect the assigned phone.")
        report = phone_readiness.inspect(client, device, connection, [READER])
        if (not report["ready"] or report["android_user"] != binding["android_user"]
                or report["user_serial"] != binding["user_serial"] or (report["packages"].get(READER) or 0) < 3):
            raise AccountChanged("Confirm the assigned Android profile, unlock the phone and open Reader v3.")
        marker = read_marker(client, device, connection, binding["android_user"])
        reviewed = [scope, workflow_id, binding, connection, name, report["packages"], marker]
        fingerprint = hashlib.sha256(json.dumps(reviewed, sort_keys=True).encode()).hexdigest()

    with session_scope() as s:
        if mode != "inspect":
            phone_operations.admission(s, lock=True)
        row = s.query(Automation).filter_by(id=workflow_id, workspace_id=workspace).with_for_update().one_or_none()
        if not row or row.phone_assignment != binding:
            raise ReviewChanged("The phone binding changed. Check the account again.")
        if mode == "clear":
            if not binding.get("app_account") or data.get("account_id") != binding["app_account"]["id"]:
                raise ReviewChanged("The account binding changed. Refresh the workflow.")
            row.phone_assignment = {k: v for k, v in binding.items() if k != "app_account"}
            return {"assignment": row.phone_assignment}
        account = s.query(AppAccount).filter_by(owner_scope=scope, name=name).one_or_none()
        if account and not _matches(account, binding, marker):
            raise AccountChanged("This name already identifies a different Reader account or phone.")
        if mode == "inspect":
            return {"name": name, "package": READER, "existing": bool(account), "fingerprint": fingerprint}
        if data.get("fingerprint") != fingerprint:
            raise ReviewChanged("The account or its phone changed. Inspect the active account again.")
        if not account:
            salt = secrets.token_hex(32)
            account = AppAccount(id=str(uuid.uuid4()), owner_scope=scope, name=name, package=READER,
                                 phone_identity=binding["identity"], user_serial=binding["user_serial"],
                                 salt=salt, proof=_proof(salt, marker))
            s.add(account)
        row.phone_assignment = {**binding, "app_account": {"id": account.id, "name": name, "package": READER}}
        return {"assignment": row.phone_assignment}
