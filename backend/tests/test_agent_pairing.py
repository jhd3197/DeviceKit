"""Plan 07 phase 3 — enroll → claim → poll pairing flow."""
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from devicekit.mixins.agent_device import AgentDeviceMixin
from devicekit.mixins.pairing import PairingMixin


class _Agent(PairingMixin, AgentDeviceMixin):
    def __init__(self):
        self.init_agent_registry()

    def broadcast(self, *a, **k):
        pass

    def notify_event(self, *a, **k):
        pass


INFO = {"model": "A03s", "manufacturer": "samsung", "serial": "R9T",
        "capabilities": {"screen_record": True}}


def test_enroll_returns_code(fresh_db):
    c = _Agent()
    r = c.enroll_agent(INFO, serial="R9T", ip="1.1.1.1")
    assert len(r["code"]) == 6
    assert r["device_id"] == "samsung_A03s"
    assert r["pairing_id"]
    # visible to the dashboard
    pending = c.list_pending_agents()
    assert len(pending) == 1


def test_claim_mints_secret_and_enrolls(fresh_db):
    c = _Agent()
    r = c.enroll_agent(INFO)
    # Before claim, poll says not claimed.
    assert c.poll_enrollment(r["pairing_id"])["claimed"] is False

    res = c.claim_pending_agent(r["code"])
    assert res["device_id"] == "samsung_A03s"
    # Device now has a secret and capabilities were carried over.
    creds = c.get_agent_secret("samsung_A03s")
    assert creds and creds["secret"]
    assert c.get_agent_capabilities("samsung_A03s") == {"screen_record": True}

    # Agent's next poll receives the secret exactly once.
    p = c.poll_enrollment(r["pairing_id"])
    assert p["claimed"] is True
    assert p["secret"] == creds["secret"]
    # Row deleted — a second poll no longer returns the secret.
    p2 = c.poll_enrollment(r["pairing_id"])
    assert p2.get("expired") is True


def test_claim_is_case_insensitive(fresh_db):
    c = _Agent()
    r = c.enroll_agent(INFO)
    res = c.claim_pending_agent(r["code"].lower())
    assert res["enrolled"] is True


def test_unknown_code_rejected(fresh_db):
    c = _Agent()
    with pytest.raises(ValueError):
        c.claim_pending_agent("ZZZZZZ")


def test_expired_code_rejected(fresh_db):
    c = _Agent()
    r = c.enroll_agent(INFO)
    # Force-expire the pending row.
    from devicekit.db import session_scope
    from devicekit.models import PendingAgent
    with session_scope() as s:
        row = s.get(PendingAgent, r["pairing_id"])
        row.expires_at = time.time() - 1
    with pytest.raises(ValueError):
        c.claim_pending_agent(r["code"])


def test_passphrase_required_when_api_key_set(fresh_db, monkeypatch):
    c = _Agent()
    r = c.enroll_agent(INFO)
    import config
    monkeypatch.setattr(config, "API_KEY", "s3cret", raising=False)
    with pytest.raises(ValueError):
        c.claim_pending_agent(r["code"], passphrase="wrong")
    # Correct passphrase works.
    res = c.claim_pending_agent(r["code"], passphrase="s3cret")
    assert res["enrolled"] is True


def test_two_identical_models_pair_independently_and_poll_once(fresh_db):
    client = _Agent()
    info = {**INFO, "installation_id": str(uuid.uuid4())}
    one = client.enroll_agent(info)
    two = client.enroll_agent({**info, "installation_id": str(uuid.uuid4())})
    assert one["device_id"] != two["device_id"]
    assert all(p["id"] != one["pairing_id"] for p in client.list_pending_agents())
    client.claim_pending_agent(one["code"])
    client.claim_pending_agent(two["code"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(client.poll_enrollment, [one["pairing_id"]] * 2))
    assert sorted(x.get("claimed") for x in results) == [False, True]
    again = client.enroll_agent(info)
    with pytest.raises(ValueError, match="already enrolled"):
        client.claim_pending_agent(again["code"])
    assert client.get_agent_secret(one["device_id"])["secret"] != client.poll_enrollment(two["pairing_id"])["secret"]


def test_claimed_secret_expires_before_collection(fresh_db):
    from devicekit.db import session_scope
    from devicekit.models import PendingAgent
    client = _Agent()
    entry = client.enroll_agent(INFO)
    client.claim_pending_agent(entry["code"])
    with session_scope() as session:
        session.get(PendingAgent, entry["pairing_id"]).expires_at = time.time() - 1
    assert client.poll_enrollment(entry["pairing_id"]) == {"claimed": False, "expired": True}
    again = client.enroll_agent(INFO)
    assert client.claim_pending_agent(again["code"])["enrolled"]
