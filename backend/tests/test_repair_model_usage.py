"""Reserve across workers and verify optional provider reporting without an external model."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from devicekit.services import repair_usage, run_limits
from devicekit.services.run_outcomes import BlockRun
from test_automation_run_limits import set_limits
from test_automation_screen import app, create, get, start


def context(app, **limits):
    flow = create(app, "Model allowance", steps=[{"type":"wait","config":{"delay":1}}])
    set_limits(app,flow,**limits)
    run_id = start(app,flow)
    return run_id, get(app,run_id)


def report(tokens, cost, status):
    return SimpleNamespace(total_tokens=tokens, cost=cost, usage_records=[{"metadata":{"cost_status":status}}])


def test_no_price_or_allowance_never_submits_and_increments_no_request(app, monkeypatch):
    run, record = context(app)
    monkeypatch.setattr(repair_usage,"estimate",lambda *_:pytest.fail("No pricing work when disabled"))
    with run_limits.using(record), pytest.raises(BlockRun) as refusal:
        repair_usage.reserve("fixture/test","instruction","resources")
    assert refusal.value.code == "model_budget_disabled" and get(app,run)["run_limits"]["used"]["repairs"] == 0
    run, record = context(app,repair_cents=5)
    def unknown(*_):
        raise BlockRun("model_price_unavailable","Unpriced model")
    monkeypatch.setattr(repair_usage,"estimate",unknown)
    with run_limits.using(record), pytest.raises(BlockRun) as refusal:
        repair_usage.reserve("fixture/test","instruction","resources")
    assert refusal.value.code == "model_price_unavailable" and get(app,run)["run_limits"]["model"]["entries"] == []


def test_two_workers_compete_for_one_reservation_and_settle_once(app, monkeypatch):
    run, record = context(app, repair_cents=1, repair_tokens=5000)
    monkeypatch.setattr(repair_usage, "estimate", lambda *_:8000)
    barrier = Barrier(2)
    def request():
        with run_limits.using(record):
            barrier.wait(4)
            try:
                return repair_usage.reserve("fixture/test","instructions","some resource IDs")
            except BlockRun as exc:
                return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = [p.result(6) for p in [pool.submit(request),pool.submit(request)]]
    assert "run_limit_repair_cost" in replies
    charge, = [r for r in replies if isinstance(r,tuple)]
    pending = get(app,run)["run_limits"]
    assert pending["model"]["microusd"] == 8000 and pending["used"]["repairs"] == 1
    repair_usage.finish(charge,report(120,.001,"estimated"))
    repair_usage.finish(charge,report(500,.2,"estimated"))
    final = get(app,run)["run_limits"]["model"]
    assert final["microusd"] == 1000 and final["tokens"] == 120 and len(final["entries"]) == 1
    with run_limits.using(record):
        next_charge = repair_usage.reserve("fixture/test","instructions","other resources")
    repair_usage.finish(next_charge,report(0,0,"unknown"))
    missing = get(app,run)["run_limits"]["model"]
    assert missing["microusd"] == 9000 and missing["entries"][-1]["state"] == "usage unavailable"


def test_actual_overage_blocks_further_calls_and_unknown_cost_retains_reservation(app, monkeypatch):
    run, record = context(app, repair_cents=2, repair_tokens=500)
    monkeypatch.setattr(repair_usage,"estimate",lambda *_:7000)
    with run_limits.using(record):
        charge = repair_usage.reserve("fixture/test","short","request")
    repair_usage.finish(charge, report(650,0,"unknown"))
    value = get(app,run)["run_limits"]["model"]
    assert value["tokens"] == 650 and value["microusd"] == 7000
    assert value["entries"][0]["state"] == "tokens recorded, cost reserved"
    with run_limits.using(record), pytest.raises(BlockRun) as refusal:
        repair_usage.reserve("fixture/test","short","request")
    assert refusal.value.code == "run_limit_repair_tokens"
