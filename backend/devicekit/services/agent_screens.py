"""Prove the connection between an ADB profile and a workspace's enrolled Android agent."""
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from contextlib import nullcontext

from sqlalchemy.exc import IntegrityError

from devicekit.db import session_scope
from devicekit.models.agent_device import AgentDevice, AgentScreenLink
from devicekit.services import phone_operations, phone_readiness
from devicekit.services.run_outcomes import BlockRun
from devicekit.services.run_reviews import owner_scope
from devicekit.services.template_catalog import ReviewChanged

PACKAGE = "com.devicekit.agent"
ACTION = "check_paired_agent"
PROOF = re.compile(r"Result: Bundle\[\{proof=(agent-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})\.([0-9a-f]{64})\}\]")
FRESH_SECONDS = 90


def _mac(key, message):
    return hmac.new(key.encode(), message.encode("ascii"), hashlib.sha256).hexdigest()


def _view(link):
    return {"agent_id": link.agent_id, "device": link.device, "android_user": link.android_user,
            "user_serial": link.user_serial, "version_code": link.version_code, "verified_at": link.verified_at,
            "id": link.generation}


def choices(session, scope):
    links = (session.query(AgentScreenLink).join(AgentDevice)
             .filter(AgentScreenLink.owner_scope == scope, AgentDevice.workspace_id == _workspace(scope))
             .order_by(AgentScreenLink.device, AgentScreenLink.android_user))
    return [_view(link) for link in links]


def _workspace(scope):
    return None if scope == "global" else scope.removeprefix("workspace:")


def _evidence(client, device):
    if not isinstance(device, str) or not device or len(device) > 200 or device not in client.get_connected_devices():
        raise ValueError("Select a connected ADB phone.")
    connection = client.screen_connection(device)
    if not connection:
        raise ReviewChanged("Reconnect the phone before inspecting its paired agent.")
    report = phone_readiness.inspect(client, device, connection, [PACKAGE])
    if not report["ready"]:
        raise ValueError(" ".join(report["blockers"]))
    challenge = secrets.token_hex(32)
    response = client.run_adb_command(["-t", str(connection[1]), "shell", "content", "call", "--user", str(report["android_user"]),
                                       "--uri", "content://com.devicekit.agent.screen", "--method", "attest", "--arg", challenge])
    match = PROOF.fullmatch(response.strip())
    if not match:
        raise ValueError("Install the full DeviceKit agent with screen linking and pair it with this host.")
    foreground = client.run_adb_command(["-t", str(connection[1]), "shell", "am", "get-current-user"]).strip()
    if foreground != str(report["android_user"]) or client.screen_connection(device) != connection:
        raise ReviewChanged("The phone connection changed during inspection.")
    return connection, report, challenge, match.groups()


def configure(client, workspace, data):
    mode = data.get("mode")
    scope = owner_scope(workspace)
    if mode == "unlink":
        with session_scope() as session:
            phone_operations.admission(session, lock=True)
            link = session.query(AgentScreenLink).filter_by(owner_scope=scope, generation=data.get("id")).one_or_none()
            if not link:
                raise ReviewChanged("The link changed. Refresh the screen list.")
            session.delete(link)
            return {"removed": True}
    if mode not in ("inspect", "link"):
        raise ValueError("Choose inspect, link or unlink.")
    device = data.get("device")
    connection, report, challenge, (agent, signature) = _evidence(client, device)
    with session_scope() as session:
        if mode == "link":
            phone_operations.admission(session, lock=True)
        row = session.get(AgentDevice, agent)
        selected = None
        if row and row.secret and row.workspace_id == workspace:
            selected = next((key for key in (row.secret, row.secret_pending) if key and hmac.compare_digest(
                _mac(key, f"devicekit/screen-link/v1\n{agent}\n{challenge}"), signature)), None)
        if not selected:
            raise ValueError("This workspace could not verify the installation's pairing key.")
        epoch = _mac(selected, "devicekit/screen-link/key-epoch")
        previous = session.get(AgentScreenLink, agent)
        if previous and (previous.identity != connection[0] or previous.user_serial != report["user_serial"] or previous.owner_scope != scope):
            raise ReviewChanged("Remove the existing installation link before linking a different Android profile.")
        plan = {"device": device, "android_user": report["android_user"], "user_serial": report["user_serial"],
                "agent_id": agent, "version_code": report["packages"][PACKAGE]}
        before = previous.generation if previous else None
        stamp = hashlib.sha256(json.dumps([scope, plan, connection, epoch, before], sort_keys=True).encode()).hexdigest()
        if mode == "inspect":
            return {**plan, "fingerprint": stamp}
        if data.get("fingerprint") != stamp:
            raise ReviewChanged("The phone or enrollment changed. Inspect it again.")
        link = previous or AgentScreenLink(agent_id=agent, owner_scope=scope)
        if not previous or previous.key_epoch != epoch:
            link.generation = str(uuid.uuid4())
        link.identity, link.device, link.android_user = connection[0], device, report["android_user"]
        link.user_serial, link.version_code = report["user_serial"], report["packages"][PACKAGE]
        link.key_epoch, link.verified_at = epoch, time.time()
        session.add(link)
        try:
            session.flush()
        except IntegrityError:
            raise ReviewChanged("A paired installation already occupies this screen profile. Review its existing link.") from None
        return _view(link)


def enrollment_key(link, row):
    return next((key for key in (row.secret, row.secret_pending) if key and hmac.compare_digest(
        link.key_epoch, _mac(key, "devicekit/screen-link/key-epoch"))), None)


def binding(session, scope, key):
    if not isinstance(key, str) or len(key) != 36:
        raise ValueError("Choose a linked phone in this workspace.")
    link = session.query(AgentScreenLink).filter_by(owner_scope=scope, generation=key).one_or_none()
    row = session.get(AgentDevice, link.agent_id) if link else None
    if not row or not row.secret or row.workspace_id != _workspace(scope) or not enrollment_key(link, row):
        raise ValueError("Relink the paired Android installation in this workspace.")
    return link, row


def validate_bindings(doc, session=None):
    nodes = (doc.get("graph") or {}).get("nodes", doc.get("steps") or [])
    linked = [(node["type"].removeprefix("dk."), node.get("config") or {}) for node in nodes
            if node.get("type","").removeprefix("dk.") in (ACTION, "check_agent_reader_item")]
    if linked:
        from devicekit.services import app_accounts
        scope = owner_scope(doc.get("workspace_id"))
        with (nullcontext(session) if session is not None else session_scope()) as selected:
            for kind, config in linked:
                try:
                    link, _ = binding(selected, scope, config.get("link_id"))
                    if kind == "check_agent_reader_item":
                        app_accounts.linked_account(selected, scope, link, config.get("account_id"))
                except ValueError as exc:
                    raise ReviewChanged(str(exc)) from None


def check(client, config, device):
    from devicekit.services.workflow_screen import current_owner_scope
    scope = current_owner_scope()
    if not scope:
        raise BlockRun("agent_link_required", "Run the saved workflow to check its workspace's paired agent.")
    with session_scope() as session:
        try:
            link, row = binding(session, scope, config.get("link_id"))
        except ValueError as exc:
            raise BlockRun("agent_link_changed", str(exc)) from None
        age = time.time() - row.last_heartbeat if row.last_heartbeat else None
        if not row.online or age is None or not 0 <= age <= FRESH_SECONDS:
            raise BlockRun("agent_offline", "The linked installation has no recent heartbeat. Reconnect its agent.")
        return {"online": True, "last_contact_seconds": int(age), "android_user_at_link": link.android_user,
                "agent_version_at_link": link.version_code}
