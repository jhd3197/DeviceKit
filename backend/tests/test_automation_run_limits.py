"""Exercise installation policies through the public workflow routes and queue."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import time

import pytest

from devicekit.db import session_scope
from devicekit.models.automation import RunBudget, ScreenReservation
from devicekit.services import run_limits
from devicekit.services.run_outcomes import BlockRun
from test_automation_screen import app, create, drain_one, fleet, get, start
from test_template_catalog import Host


def set_limits(app, flow, **changes):
    url = f"/automations/{flow}/limits"
    old = app.get(url).json["limits"]
    response = app.put(url, json={"previous": old, "limits": {**old, **changes}})
    assert response.status_code == 200, response.json
    return old


def graph(*nodes):
    return {"version": 1, "nodes": list(nodes), "edges": [
        {"id": str(i), "source": left["id"], "target": right["id"]}
        for i, (left, right) in enumerate(zip(nodes, nodes[1:]))], "meta": {}}


def test_reviewed_limits_are_local_and_a_queued_run_keeps_its_policy(app):
    wait = {"type": "wait", "config": {"delay": 1}}
    flow = create(app, "Two short waits", steps=[wait, wait])
    url = f"/automations/{flow}/limits"
    old = set_limits(app, flow, attempts=1)
    run = start(app, flow)
    assert app.get(url, headers={"Workspace": "other"}).status_code == 404
    assert app.put(url, json={"previous": old, "limits": old}).status_code == 409
    before = set_limits(app, flow, attempts=2)
    assert app.put(url, json={"previous": {**before, "attempts": 2}, "limits": {"attempts": True}}).status_code == 400
    drain_one()
    detail = get(app, run)
    assert detail["status"] == "blocked" and detail["trigger"]["outcome"]["code"] == "run_limit_attempts"
    assert detail["run_limits"]["used"]["attempts"] == 1
    assert [step["status"] for step in detail["step_results"]] == ["completed", "blocked"]
    next_run = start(app, flow)
    drain_one()
    assert get(app, next_run)["status"] == "completed"


def test_deadline_interrupts_wait_and_releases_the_phone(app, fleet):
    flow = create(app, "Timed wait", steps=[{"type": "wait", "config": {"delay": 30000}}])
    set_limits(app, flow, seconds=1)
    run = start(app, flow, device_id="usb")
    began = time.monotonic()
    drain_one()
    detail = get(app, run)
    assert time.monotonic() - began < 5
    assert detail["trigger"]["outcome"]["code"] == "run_timeout"
    assert detail["step_results"][0]["status"] == "blocked"
    with session_scope() as s:
        assert s.query(ScreenReservation).count() == 0


def test_expired_queued_run_never_starts_an_action(app):
    flow = create(app, "Worker", steps=[{"type": "wait", "config": {"delay": 1}}])
    run = start(app, flow)
    with session_scope() as s:
        s.get(RunBudget, run).deadline_at = time.time() - 60
    drain_one()
    detail = get(app, run)
    assert detail["trigger"]["outcome"]["code"] == "run_timeout"
    assert detail["run_limits"]["used"]["attempts"] == 0


def test_inline_children_and_loop_items_spend_the_parent_allowance(app):
    loop = {"id": "loop", "type": "for-each", "config": {"source": "[1,2,3]"}}
    child = create(app, "Loop", graph=graph(loop))
    nodes = [{"id": name, "type": "call-flow", "config": {"flowId": child}} for name in ("one", "two")]
    parent = create(app, "Two loops", graph=graph(*nodes))
    set_limits(app, parent, items=5)
    run = start(app, parent)
    drain_one()
    detail = get(app, run)
    assert detail["trigger"]["outcome"]["code"] == "run_limit_items", detail
    assert detail["run_limits"]["used"] == {"items": 3, "attempts": 4, "branches": 0, "repairs": 0}


def test_concurrent_workers_cannot_both_spend_the_last_attempt(app):
    flow = create(app, "One", steps=[{"type":"wait", "config":{"delay":1}}])
    set_limits(app, flow, attempts=1)
    run = start(app, flow)
    record = get(app, run)
    ready = Barrier(2)
    def spend():
        with run_limits.using(record):
            ready.wait(5)
            try:
                run_limits.consume("attempts")
            except BlockRun as exc:
                return exc.code
            return "reserved"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(spend) for _ in range(2)]
        assert sorted(f.result(5) for f in futures) == ["reserved", "run_limit_attempts"]
    assert get(app, run)["run_limits"]["used"]["attempts"] == 1


def test_node_retries_have_a_separate_ceiling(app, monkeypatch):
    calls = []
    def fail(*args):
        calls.append(1)
        raise ValueError("test failure")
    monkeypatch.setitem(Host._ext_step_types, "failing_read", {"execute": fail, "execution_target":"host"})
    node = {"id":"read", "type":"dk.failing_read", "retry":{"count": 50}, "config":{}}
    flow = create(app, "Bounded retries", graph=graph(node))
    set_limits(app, flow, retries=2)
    run = start(app, flow)
    drain_one()
    detail = get(app, run)
    assert detail["status"] == "failed"
    assert len(calls) == detail["run_limits"]["used"]["attempts"] == 3
