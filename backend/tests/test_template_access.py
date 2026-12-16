"""Review remote access on the local host and fence concurrent policy writers."""
from concurrent.futures import ThreadPoolExecutor
import json
import sys
import time
from types import SimpleNamespace

from flask import Flask, g, request
import pytest

from devicekit.routes.settings import make_blueprint
import template_host
import template_policy


@pytest.fixture
def access(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVICEKIT_TEMPLATE_HOST_DIR", str(tmp_path))
    template_policy.save(tmp_path / "policy.json", {"host":"127.0.0.1", "templates":{"worker": {"id": "internal"}},
        "clients": {"laptop": {"id": "private-client-uuid", "ip": "127.0.0.1", "hash": "sensitive-hash",
                              "templates": ["worker"]}}})
    app = Flask(__name__)
    app.register_blueprint(make_blueprint(None, None))
    @app.before_request
    def identity():
        g.principal = SimpleNamespace(is_admin=True, kind=request.headers.get("Test-Principal", "user"), username="Operator")
    return app.test_client(), tmp_path / "policy.json"


def test_admin_can_only_restrict_grants_and_sees_redacted_history(access):
    client, path = access
    url = "/settings/template-access"
    assert client.get(url, headers={"Test-Principal":"apikey"}).status_code == 403
    response = client.get(url)
    assert response.headers["Cache-Control"] == "no-store"
    assert all(v not in response.text for v in ("sensitive-hash","private-client-uuid","internal"))
    fp = response.json["fingerprint"]
    args = {"action": "shorten", "client": "laptop", "expires_at": time.time()+300, "fingerprint": fp}
    result = client.post(url, json=args)
    assert result.status_code == 200 and result.json["clients"][0]["expires_at"] == args["expires_at"]
    assert client.post(url, json={**args,"action":"revoke"}).status_code == 409
    assert client.post(url, json={**args,"expires_at":time.time()+900,"fingerprint":result.json["fingerprint"]}).status_code == 400
    removed = client.post(url, json={"action":"revoke","client":"laptop","fingerprint":result.json["fingerprint"]})
    assert removed.json["clients"] == []
    assert [x["action"] for x in removed.json["history"]] == ["revoke","shorten"]
    assert template_policy.read(path)["templates"] == {"worker":{"id":"internal"}}


def test_cli_and_dashboard_writers_share_the_same_compare_and_save(access, monkeypatch):
    _, path = access
    monkeypatch.setattr(sys, "argv", ["template_host", "--dir", str(path.parent), "grant",
                        "second", "127.0.0.1", "f"*64, "worker", "--expires-in-hours", "1"])
    template_host.main()
    start = template_policy.read(path)
    assert 3500 < start["clients"]["second"]["expires_at"]-time.time() <= 3600
    assert start["history"][-1]["action"] == "grant"
    fp = template_policy.fingerprint(start)
    def restrict(name):
        try:
            template_policy.restrict({"client":name, "fingerprint":fp, "action":"revoke"}, "Operator")
            return "changed"
        except template_policy.PolicyChanged:
            return "stale"
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(restrict, ("second", "laptop"))) == ["changed", "stale"]
    final = template_policy.read(path)
    assert len(final["clients"]) == 1 and len(final["history"]) == 2
    assert "ffff" not in json.dumps(final["history"])
