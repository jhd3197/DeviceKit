"""RustDesk-style agent enrollment / pairing (plan 07 phase 3).

Flow (ported from ServerKit's ``pairing_service.py``):

1. **enroll** — the on-device agent POSTs its device info and gets back a short, rotating
   6-character ``code`` (ambiguous characters removed) plus a ``pairing_id`` it polls. A
   ``PendingAgent`` row holds the request until claimed or expired.
2. **claim** — an operator types the code into the dashboard (optionally confirming with the
   panel passphrase). The backend mints a per-device HMAC secret, promotes the device into
   ``agent_devices``, and stamps the pending row ``claimed`` with the ``issued_secret``.
3. **poll** — the agent's next poll of ``pairing_id`` receives ``{claimed, device_id,
   secret}`` exactly once; the row is then deleted and the agent switches to signed requests.

Beats the open ``/agent-device/register`` path: an unenrolled agent gets no credentials, so
with ``AGENT_ENROLLMENT_REQUIRED`` on it cannot report at all until an operator claims it.
"""
import time
import hashlib
import secrets
import logging

from devicekit.db import lock_for_edit, session_scope
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from devicekit.agent_capabilities import normalize_capabilities, extract_agent_version
from devicekit.agent_identity import registration_id
from devicekit.models import AgentDevice, PendingAgent

logger = logging.getLogger(__name__)

# Unambiguous alphabet (no 0/O/1/I/L) for a code a human reads off a phone screen.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_CODE_LEN = 6
_PAIRING_TTL = 600  # seconds a code stays claimable


class PairingMixin:
    """Enroll → claim → poll pairing flow backed by ``PendingAgent`` rows."""

    @staticmethod
    def _generate_pairing_code():
        return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LEN))

    @staticmethod
    def _expire_pending(session, row):
        # A claimed code that was never collected must not strand its installation.
        # An independent rotation owns its new key and must be preserved.
        if row.claimed and row.issued_secret:
            session.query(AgentDevice).filter_by(device_id=row.device_id, secret=row.issued_secret,
                                                  secret_pending=None).update({"secret": None})
        session.delete(row)

    def _prune_expired_pending(self):
        now = time.time()
        with session_scope() as s:
            expired = s.scalars(lock_for_edit(s, select(PendingAgent).where(PendingAgent.expires_at < now))).all()
            for row in expired:
                self._expire_pending(s, row)

    def enroll_agent(self, info, serial=None, ip=None):
        """Start enrollment. Returns ``{pairing_id, code, device_id, expires_at}``."""
        self._prune_expired_pending()
        info = info or {}
        device_id = registration_id(info)
        now = time.time()

        # Fresh, unique code across live pending rows.
        with session_scope() as s:
            for _ in range(10):
                code = self._generate_pairing_code()
                exists = s.query(PendingAgent).filter_by(code=code, claimed=False).first()
                if not exists:
                    break
            else:
                raise ValueError("Pairing codes are busy. Try again.")
            row = PendingAgent(
                code=code, device_id=device_id, info=info, serial=serial,
                created_at=now, expires_at=now + _PAIRING_TTL, claimed=False,
                last_ip=ip)
            s.add(row)
            s.flush()
            result = {
                "pairing_id": row.id,
                "code": row.code,
                "device_id": device_id,
                "expires_at": row.expires_at,
            }
        logger.info("Agent enrollment started for %s", device_id)
        return result

    def poll_enrollment(self, pairing_id):
        """Agent polls its pairing. Returns ``{claimed: False}`` while pending; once claimed,
        returns ``{claimed: True, device_id, secret}`` exactly once, then deletes the row."""
        now = time.time()
        with session_scope() as s:
            row = s.scalar(lock_for_edit(s, select(PendingAgent).filter_by(id=pairing_id)))
            if not row:
                return {"claimed": False, "expired": True}
            if row.expires_at < now:
                self._expire_pending(s, row)
                return {"claimed": False, "expired": True}
            if not row.claimed:
                return {"claimed": False, "code": row.code, "expires_at": row.expires_at}
            # Claimed — hand the secret over exactly once, then delete.
            payload = {
                "claimed": True,
                "device_id": row.device_id,
                "secret": row.issued_secret,
            }
            # Only one concurrent poll may consume the issued credential.
            if s.query(PendingAgent).filter_by(id=pairing_id, claimed=True).delete(synchronize_session=False) != 1:
                return {"claimed": False, "expired": True}
        return payload

    def list_pending_agents(self):
        self._prune_expired_pending()
        with session_scope() as s:
            rows = s.query(PendingAgent).filter_by(claimed=False).order_by(
                PendingAgent.created_at.desc()).all()
            return [{**r.to_dict(), "id": hashlib.sha256(r.id.encode()).hexdigest()[:12]} for r in rows]

    def claim_pending_agent(self, code, passphrase=None):
        """Operator claims a pairing code. Mints a secret, promotes the device, and marks the
        pending row claimed. Returns ``{device_id, ...}`` or raises ``ValueError``."""
        # Optional passphrase gate: when an API key is configured, require it to match.
        try:
            from config import API_KEY
        except Exception:
            API_KEY = ""
        if API_KEY and passphrase != API_KEY:
            raise ValueError("invalid passphrase")

        now = time.time()
        code = (code or "").strip().upper()
        try:
            with session_scope() as s:
                pending = lock_for_edit(s, select(PendingAgent).filter_by(code=code, claimed=False))
                rows = s.scalars(pending.limit(2)).all()
                if len(rows) != 1:
                    raise ValueError("unknown, ambiguous or already-claimed code")
                row = rows[0]
                if row.expires_at < now:
                    raise ValueError("pairing code expired")
                device_id, info = row.device_id, row.info or {}
                device = s.scalar(select(AgentDevice).filter_by(device_id=device_id).with_for_update())
                if device is None:
                    device = AgentDevice(device_id=device_id, registered_at=now)
                    s.add(device)
                if device.secret:
                    raise ValueError("This installation is already enrolled. Use its existing key or rotate the key.")
                device.info, device.serial, device.last_ip = info, row.serial, row.last_ip
                device.capabilities = normalize_capabilities(info.get("capabilities"))
                device.agent_version, device.agent_version_code = extract_agent_version(info)
                device.online = False
                device.secret = row.issued_secret = self._generate_secret()
                row.claimed = True
        except IntegrityError as exc:
            raise ValueError("This installation was claimed concurrently. Review its enrollment.") from exc

        with self._agent_registry_lock:
            old = self._agent_device_states.get(device_id)
            if old and (old.get("last_heartbeat") or 0) <= now:
                old["online"] = False
                self._fail_inflight_commands(device_id, "AGENT_ENROLLED", old.get("conn_token"))

        try:
            self.notify_event(
                "agent.enrolled",
                data={"device_id": device_id,
                      "device_name": info.get("model") or device_id},
                subject_type="device", subject_id=device_id)
        except Exception:
            pass
        try:
            self.broadcast("agent_enrolled", {"device_id": device_id})
        except Exception:
            pass
        logger.info(f"Agent enrolled via pairing: {device_id}")
        return {"device_id": device_id, "enrolled": True}
