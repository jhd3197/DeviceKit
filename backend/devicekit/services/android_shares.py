"""Import only links the phone owner saved in the enrolled agent's Android Sharesheet target."""
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import time
import uuid

from devicekit.db import session_scope
from devicekit.models.agent_device import AndroidShareReceipt
from devicekit.services import agent_screens, feed_connections, phone_operations, phone_readiness, source_intake
from devicekit.services.run_reviews import owner_scope
from devicekit.services.template_catalog import ReviewChanged

HEX = re.compile("[a-f0-9]{64}")
ANSWER = re.compile(r"Result: Bundle\[\{reply=([a-zA-Z0-9_.-]{1,96000})\}\]")
ZERO = "0" * 64


@dataclass(frozen=True)
class Installation:
    device: str
    identity: str
    user: int
    user_serial: int
    agent: str
    epoch: str
    key: str = field(repr=False)


def _select(session, scope, link):
    entry, row = agent_screens.binding(session, scope, link)
    return Installation(entry.device, entry.identity, entry.android_user, entry.user_serial, entry.agent_id,
                        entry.key_epoch, agent_screens.enrollment_key(entry, row))


def _source(session, scope, source_id, revision, *, lock=False):
    source = feed_connections._source(session, scope, source_id)
    if lock:
        session.refresh(source, with_for_update=True)
    if source.kind not in source_intake.SHARES or not source.enabled or type(revision) is not int or source.revision != revision:
        raise ReviewChanged("Refresh the enabled shared-link connection before importing.")
    return source


def _call(client, phone, transport, method, arg):
    raw = client.run_adb_command(["-t", str(transport), "shell", "content", "call", "--user", str(phone.user),
                                 "--uri", "content://com.devicekit.agent.screen", "--method", "share-"+method, "--arg", arg])
    match = ANSWER.fullmatch(raw.strip())
    if not match:
        raise ReviewChanged("The paired agent could not confirm the shares. Check its connection and full-agent version.")
    return match[1]


def _proof(phone, purpose, nonce, digest):
    return agent_screens._mac(phone.key, f"devicekit/share/v1\n{phone.agent}\n{purpose}\n{nonce}\n{digest}")


def _exchange(client, phone, connection, purpose, digest=ZERO):
    if client.screen_connection(phone.device) != connection:
        raise ReviewChanged("Reconnect the reviewed phone before importing its links.")
    transport = connection[1]
    nonce = _call(client, phone, transport, "challenge", purpose)
    if not HEX.fullmatch(nonce):
        raise ReviewChanged("The paired agent returned an invalid challenge.")
    signed = _proof(phone, purpose, nonce, digest)
    result = _call(client, phone, transport, purpose, ".".join((nonce, digest, signed)))
    current = client.run_adb_command(["-t", str(transport), "shell", "am", "get-current-user"]).strip()
    if current != str(phone.user) or client.screen_connection(phone.device) != connection:
        raise ReviewChanged("The reviewed Android profile or transport changed.")
    if purpose == "ack":
        if not hmac.compare_digest(result, _proof(phone, "removed", nonce, digest)):
            raise ReviewChanged("The phone could not confirm removal of the imported batch.")
        return
    encoded, _, signature = result.partition(".")
    if not HEX.fullmatch(signature):
        raise ReviewChanged("The paired agent could not verify the shared batch.")
    try:
        payload = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
    except ValueError:
        raise ReviewChanged("The paired agent returned an invalid batch.") from None
    digest = hashlib.sha256(payload).hexdigest()
    if not hmac.compare_digest(signature, _proof(phone, "result", nonce, digest)):
        raise ReviewChanged("The paired agent could not verify the shared batch.")
    try:
        batch = json.loads(payload)
    except (ValueError, RecursionError):
        raise ValueError("The phone returned invalid share data.") from None
    if not isinstance(batch, list) or len(batch) > 8:
        raise ValueError("The phone returned an oversized share batch.")
    return batch, digest


def _entries(batch, source, now):
    entries, titles, ids = [], [], set()
    expired = 0
    for item in batch:
        if not isinstance(item, dict) or set(item) != {"id", "title", "url", "added_ms"}:
            raise ValueError("Each phone share must include a title, link, timestamp and unique ID.")
        key = item["id"]
        if (not isinstance(key, str) or not re.fullmatch(r"[0-9a-f-]{36}", key)
                or str(uuid.UUID(key, version=4)) != key or key in ids
                or not isinstance(item["title"], str) or not 1 <= len(item["title"]) <= 300
                or not item["title"].isprintable() or type(item["added_ms"]) is not int
                or not 0 < item["added_ms"] <= (now + 300)*1000):
            raise ValueError("The phone returned an invalid share ID, date or title.")
        ids.add(key)
        stamp = datetime.fromtimestamp(item["added_ms"]/1000, timezone.utc).isoformat()
        values, report = source_intake._entry({"id":item["url"], "url":item["url"], "title":item["title"],
                                               "published_at":stamp}, source, now)
        if values:
            entries.append((key, values[0]))
        expired += report["skipped"]["stale"]
        titles.append({"title":item["title"], "url":item["url"]})
    return entries, titles, ids, expired


def transfer(client, workspace, data):
    if (not isinstance(data, dict) or not {"source_id", "revision", "link_id"} <= data.keys()
            or data.keys() - {"source_id", "revision", "link_id", "commit", "fingerprint"}
            or type(data.get("commit", False)) is not bool):
        raise ValueError("Choose a local source and paired installation.")
    scope = owner_scope(workspace)
    source_id, link = data["source_id"], data["link_id"]
    with session_scope() as session:
        phone = _select(session, scope, link)
        _source(session, scope, source_id, data["revision"])
    connection = client.screen_connection(phone.device)
    if not connection or connection[0] != phone.identity:
        raise ReviewChanged("Reconnect the paired phone to import its saved links.")
    readiness = phone_readiness.inspect(client, phone.device, connection, [agent_screens.PACKAGE])
    if (not readiness["ready"] or readiness["android_user"] != phone.user or readiness["user_serial"] != phone.user_serial):
        raise ReviewChanged("Unlock the linked Android user before importing its saved links.")
    batch, digest = _exchange(client, phone, connection, "read")
    now = time.time()
    commit = data.get("commit", False)
    with session_scope() as session:
        if commit:
            # Serialize via the same host lock as identity changes, then lock the destination.
            phone_operations.admission(session, lock=True)
        if _select(session, scope, link) != phone:
            raise ReviewChanged("The installation changed during import.")
        source = _source(session, scope, source_id, data["revision"], lock=commit)
        intake = source_intake._intake(session, source)
        entries, titles, ids, expired = _entries(batch, source, now)
        prior = {item for item, in session.query(AndroidShareReceipt.item_id).filter(
            AndroidShareReceipt.key_epoch == phone.epoch, AndroidShareReceipt.item_id.in_(ids))}
        fingerprint = hashlib.sha256(json.dumps([scope, link, connection, digest, source_id, source.revision,
                                                sorted(prior), expired], sort_keys=True).encode()).hexdigest()
        plan = {"items":titles, "previously_imported":len(prior), "expired":expired, "fingerprint":fingerprint}
        if not commit:
            return plan
        if fingerprint != data.get("fingerprint"):
            raise ReviewChanged("The selected links or source changed. Review the import again.")
        # Different shares of the same URL have distinct phone receipts, but one workspace source item.
        unique = {entry["key"]:entry for key, entry in entries if key not in prior}
        staged = source_intake._stage(session, source, intake, list(unique.values()), {}, now) if unique else {"staged":0}
        for key in ids - prior:
            session.add(AndroidShareReceipt(key_epoch=phone.epoch, item_id=key, source_id=source_id, received_at=now))
    acknowledged = True
    if ids:
        try:
            _exchange(client, phone, connection, "ack", digest)
        except (ValueError, OSError):
            acknowledged = False
    return {"staged":staged["staged"], "previously_imported":len(prior), "expired":expired,
            "acknowledged":acknowledged}
