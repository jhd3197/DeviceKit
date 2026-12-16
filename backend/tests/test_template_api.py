"""Template grants, atomic publication and TLS. No live phone, feed or service."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import json
import secrets
import socket
import ssl
import stat
import sys
import threading
import time
import uuid
import zipfile

import pytest
import uvicorn
from starlette.testclient import TestClient

from devicekit.db import session_scope
from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG, JobService
from devicekit.models import AutomationRun
from devicekit.queue_bus.service import QueueBusService
from devicekit.template_api import approval, make_app
from template_host import initialize, private_ip, save

WAIT = {"steps": [{"type": "wait", "config": {"delay": 1}}]}
TOKEN = secrets.token_hex(32)


def principal(ip="testclient", token=TOKEN, names=("demo",)):
    return {"id": str(uuid.uuid4()), "hash": hashlib.sha256(token.encode()).hexdigest(),
            "ip": ip, "templates": list(names)}


def headers(token=TOKEN):
    return {"Authorization": "Bearer " + token, "Idempotency-Key": str(uuid.uuid4())}


@pytest.fixture
def host(fresh_db, tmp_path):
    QueueBusService.ensure_queue(GROUP_SLUG, QUEUE_SLUG)
    policy = {"clients": {"pc": principal()},
              "templates": {"demo": approval("demo", WAIT, "private-serial")}}
    path = tmp_path / "policy.json"
    save(path, policy)
    with TestClient(make_app(path), base_url="https://host") as c:
        yield c, policy, path


def test_closed_surface_and_no_overrides(host):
    c, policy, path = host
    url = "/v1/templates/demo/runs"
    assert c.post(url).status_code == 401
    assert c.post(url, headers=headers("0"*64)).status_code == 401
    assert c.get("http://host/v1/templates", headers=headers()).status_code == 401
    assert c.post(url, headers={"Authorization": "Bearer " + TOKEN}).status_code == 400
    assert c.post(url, headers=headers(), json={"dry_run": False}).status_code == 400
    assert c.post(url+"?device_id=override", headers=headers()).status_code == 400
    for route in ["/api/v1/automations", "/hooks/foo", "/ext/devicekit-whatsapp/send",
                  "/v1/templates/not-approved/runs"]:
        assert c.post(route, headers=headers()).status_code == 404
    policy["clients"]["pc"]["ip"] = "192.168.0.42"
    save(path, policy)
    assert c.post(url, headers={**headers(), "X-Forwarded-For": "192.168.0.42"}).status_code == 401
    assert JobService.count() == 0


def test_host_pause_preserves_idempotent_results_and_allows_fresh_work_after_resume(host):
    from devicekit.services.phone_operations import set_paused
    c, _, _ = host
    url = "/v1/templates/demo/runs"
    key = headers()
    original = c.post(url, headers=key).json()
    set_paused(True, 0, "Private operator note", "admin")
    assert c.post(url, headers=key).json()["run_id"] == original["run_id"]
    refused = c.post(url, headers=headers())
    assert refused.status_code == 503 and "admission_paused" in refused.text and "Private" not in refused.text
    assert JobService.count() == 1
    set_paused(False, 1, "", "admin")
    with session_scope() as session:
        prior = session.get(AutomationRun, original["run_id"])
        prior.started_at -= 30
        prior.status = "blocked"
        prior.trigger = {**prior.trigger, "outcome": {"code": "admission_paused"}}
    assert c.get("/v1/runs/" + original["run_id"], headers=key).json()["result"] == "admission_paused"
    new = c.post(url, headers=headers())
    assert new.status_code == 202
    with session_scope() as session:
        assert session.get(AutomationRun, new.json()["run_id"]).trigger["admission_generation"] == 1


@pytest.mark.parametrize("change", ["revoke", "expire", "replace", "remove_policy", "old_request", "handler_changed"])
def test_worker_rechecks_grant_before_any_approved_action(host, monkeypatch, change):
    from devicekit.jobs import registry
    from devicekit.jobs.consumer import JobConsumer
    from test_template_catalog import Host
    c, policy, path = host
    local = Host()
    local.init_jobs()
    monkeypatch.setattr(local, "screen_connection", lambda *_: pytest.fail("Unexpected phone probe"), raising=False)
    try:
        run = c.post("/v1/templates/demo/runs", headers=headers()).json()["run_id"]
        if change == "old_request":
            with session_scope() as session:
                session.get(AutomationRun, run).started_at -= 901
        elif change == "remove_policy":
            path.unlink()
        elif change == "handler_changed":
            monkeypatch.setattr(local, "_ext_step_types", {"wait": {"execute": lambda *_: pytest.fail("Unexpected handler")}})
        else:
            if change == "revoke":
                del policy["clients"]["pc"]
            elif change == "expire":
                policy["clients"]["pc"]["expires_at"] = time.time() - 1
            else:
                policy["templates"]["demo"]["steps"] = [{"type": "wait", "config": {"delay": 45}}]
            save(path, policy)
        message, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
        JobConsumer().process_message(message)
        record = local.get_automation_run(run)
        assert record["status"] == "blocked" and not record["step_results"]
        assert record["trigger"]["outcome"]["code"] == ("request_expired" if change == "old_request" else "approval_changed")
        if change in ("revoke", "expire"):
            assert c.get("/v1/templates", headers=headers()).status_code == 401
    finally:
        registry.clear()


def test_concurrent_retry_after_restart_ownership_and_revoke(host):
    c, policy, path = host
    h = headers()
    url = "/v1/templates/demo/runs"
    with ThreadPoolExecutor(4) as pool:
        responses = list(pool.map(lambda _: c.post(url, headers=h), range(4)))
    assert sorted(r.status_code for r in responses) == [200, 200, 200, 202]
    assert JobService.count() == 1
    run_id = responses[0].json()["run_id"]
    with TestClient(make_app(path), base_url="https://host") as restarted:
        assert restarted.post(url, headers=h).json()["run_id"] == run_id
    assert c.post(url, headers=headers()).status_code == 429
    with session_scope() as s:
        row = s.get(AutomationRun, run_id)
        row.status, row.error = "failed", "private-feed-token"
        row.step_results = [{"output": "private-text", "failure_screenshot": "private-image"}]
    result = "/v1/runs/" + run_id
    response = c.get(result, headers=h)
    assert response.json()["result"] == "check_host"
    assert "private" not in response.text
    token2 = secrets.token_hex(32)
    policy["clients"]["pc2"] = principal(token=token2)
    save(path, policy)
    assert c.get(result, headers=headers(token2)).status_code == 404
    policy["templates"]["demo"] = approval("demo", WAIT, "different-device")
    save(path, policy)
    assert c.get(result, headers=h).status_code == 404
    assert c.post(url, headers=h).status_code == 409
    del policy["clients"]["pc"]
    save(path, policy)
    assert c.get(result, headers=h).status_code == 401


def test_queue_error_rolls_back_reservation(host, monkeypatch):
    c, _, _ = host
    url, h = "/v1/templates/demo/runs", headers()
    with monkeypatch.context() as m:
        def fail(*args, **kwargs):
            raise RuntimeError("unavailable")
        m.setattr(QueueBusService, "send", fail)
        assert c.post(url, headers=h).status_code == 503
    assert JobService.count() == 0
    assert c.post(url, headers=h).status_code == 202


@pytest.mark.parametrize("step", [
    {"type": "adb_shell", "config": {}},
    {"type": "whatsapp_send", "config": {"dry_run": "yes"}},
    {"type": "whatsapp_post_channel", "config": {"post_key": "piezas", "dry_run": "no"}},
    {"type": "whatsapp_post_channel", "config": {"post_key": "{{key}}", "dry_run": "yes"}},
    {"type": "wait", "config": {"device_id": "override", "delay": 1}},
])
def test_forbidden_steps(step):
    with pytest.raises(ValueError):
        approval("demo", {"steps": [step]}, "serial")


def test_rejects_graph_and_non_lan_addresses():
    with pytest.raises(ValueError):
        approval("demo", {**WAIT, "graph": {"nodes": []}}, "serial")
    for ip in ("0.0.0.0", "::", "198.51.100.5", "192.168.1.0/24", "169.254.0.1"):
        with pytest.raises(ValueError):
            private_ip(ip)


def test_public_kit_over_real_tls(fresh_db, tmp_path, monkeypatch, capsys):
    from devicekit.jobs import registry
    from devicekit.jobs.consumer import JobConsumer
    from test_template_catalog import Host
    local = Host()
    local.init_jobs()
    directory = tmp_path / "host"
    ip = "127.0.0.1"
    kit = initialize(directory, ip)
    with zipfile.ZipFile(kit) as z:
        assert set(z.namelist()) == {"devicekit_remote.py", "server.json"}
        z.extractall(tmp_path)
    spec = importlib.util.spec_from_file_location("remote", tmp_path / "devicekit_remote.py")
    remote = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(remote)
    monkeypatch.setattr(remote, "state_dir", lambda: tmp_path / "pc")
    assert remote.main(["pair"]) == 0
    pairing = capsys.readouterr().out.split()[-1]
    key_file, = (tmp_path / "pc").glob("*.key")
    token = remote.credential(key_file.stem)
    with ThreadPoolExecutor(max_workers=6) as pool:
        pairs = list(pool.map(lambda _: remote.credential("concurrent", True), range(6)))
    assert len(set(pairs)) == 1
    (key_file.parent / "concurrent.key").unlink()
    if sys.platform == "win32":
        assert key_file.read_text().startswith("dpapi1:")
        # An existing kit can upgrade its local credential without a host grant change.
        key_file.write_text(token, encoding="ascii")
        assert remote.main(["pair"]) == 0
        assert capsys.readouterr().out.split()[-1] == pairing
        assert key_file.read_text().startswith("dpapi1:")
        copied = key_file.parent / "wrong-host.key"
        copied.write_bytes(key_file.read_bytes())
        with pytest.raises(ValueError):
            remote.credential("wrong-host", True)
        copied.write_text("dpapi1:aW52YWxpZA==", encoding="ascii")
        with pytest.raises(ValueError):
            remote.credential("wrong-host", True)
        copied.unlink()
    else:
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert hashlib.sha256(token.encode()).hexdigest() == pairing
    path = directory / "policy.json"
    save(path, {"clients": {"pc": principal(ip, token)},
                "templates": {"demo": approval("demo", WAIT, "serial")}})
    QueueBusService.ensure_queue(GROUP_SLUG, QUEUE_SLUG)
    with socket.socket() as sock:
        sock.bind((ip, 0))
        server = uvicorn.Server(uvicorn.Config(
            make_app(path), ssl_certfile=str(directory / "server.pem"),
            ssl_keyfile=str(directory / "server.key"), log_config=None,
            proxy_headers=False, access_log=False, ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.025)
            assert server.started
            profile = json.loads((tmp_path / "server.json").read_text())
            profile["port"] = sock.getsockname()[1]
            save(tmp_path / "server.json", profile)
            # Changing route or identity after pairing must fail before the HTTP request is written.
            from unittest.mock import Mock
            for source, peer, expected_error in (
                ("203.0.113.12", ssl.PEM_cert_to_DER_cert(profile["certificate"]), ValueError),
                (ip, b"another endpoint", ssl.SSLCertVerificationError),
            ):
                connection = Mock()
                connection.sock.getsockname.return_value = (source, 5000)
                connection.sock.getpeercert.return_value = peer
                with monkeypatch.context() as scoped:
                    scoped.setattr(remote, "connection", lambda _: connection)
                    with pytest.raises(expected_error):
                        remote.request(profile, token, "GET", "/v1/templates")
                connection.request.assert_not_called()
                connection.close.assert_called_once()
            assert remote.main(["doctor"]) == 0
            assert json.loads(capsys.readouterr().out) == {"host":ip, "port":profile["port"], "local_ip":ip, "tls_verified":True}
            key = str(uuid.uuid4())
            assert remote.main(["run", "demo", "--request-id", key, "--no-wait"]) == 0
            run_id = json.loads(capsys.readouterr().out)["run_id"]
            assert remote.main(["result", run_id]) == 0
            assert json.loads(capsys.readouterr().out)["status"] == "queued"
            message, = QueueBusService.receive(GROUP_SLUG, QUEUE_SLUG)
            JobConsumer().process_message(message)
            assert remote.main(["run", "demo", "--request-id", key]) == 0
            retried = json.loads(capsys.readouterr().out)
            assert retried["run_id"] == run_id and retried["status"] == "completed"
            assert remote.main(["result", run_id]) == 0
            assert json.loads(capsys.readouterr().out)["completed_steps"] == 1
            assert JobService.count() == 1
            initialize(tmp_path / "other", ip)
            profile["certificate"] = (tmp_path / "other/server.pem").read_text()
            with pytest.raises(ssl.SSLCertVerificationError):
                remote.request(profile, token, "GET", "/v1/templates")
            save(tmp_path / "server.json", profile)
            assert remote.main(["doctor"]) == 1
            blocked = json.loads(capsys.readouterr().out)
            assert not blocked["tls_verified"] and "clocks" in blocked["guidance"]
            assert len(list((tmp_path / "pc").glob("*.key"))) == 1
            monkeypatch.setattr(remote, "local_address", lambda *_:"203.0.113.12")
            with pytest.raises(ValueError, match="trusted LAN"):
                remote.main(["pair"])
            save(tmp_path / "server.json", {**profile, "host":"203.0.113.21"})
            with pytest.raises(ValueError, match="private IPv4"):
                remote.main(["list"])
        finally:
            server.should_exit = True
            thread.join(5)
            registry.clear()
