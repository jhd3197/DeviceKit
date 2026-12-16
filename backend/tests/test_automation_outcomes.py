"""Expected source outcomes stop both engines before a phone or a retry is used."""
import pytest

from devicekit_sdk import BlockRun, SkipRun
from test_automation_screen import app, create, drain_one, get, start
from test_template_catalog import Host


@pytest.mark.parametrize("kind", ["linear", "graph"])
@pytest.mark.parametrize("outcome,status", [(SkipRun, "skipped"), (BlockRun, "blocked")])
def test_source_outcome_preempts_phone_retry_and_remaining_steps(app, monkeypatch, kind, outcome, status):
    calls = []
    def prepare(config):
        calls.append("read")
        raise outcome("source_state", "Edition precondition.")
    def unexpected(*args):
        pytest.fail("A source precondition reached the phone.")
    monkeypatch.setattr(Host, "screen_connection", unexpected, raising=False)
    monkeypatch.setitem(Host._ext_step_types, "edition", {"prepare": prepare, "execute": unexpected})
    if kind == "linear":
        flow = create(app, "Source", steps=[{"type": "edition", "config": {}}, {"type": "tap", "config": {}}])
    else:
        graph = {"version": 1, "nodes": [{"id": "source", "type": "dk.edition", "config": {}, "retry": {"count": 2}},
                 {"id": "tap", "type": "dk.tap", "config": {}}],
                 "edges": [{"id": "e", "source": "source", "target": "tap"}]}
        flow = create(app, "Source", graph=graph)
    run_id = start(app, flow, device_id="offline")
    drain_one()
    result = get(app, run_id)
    assert result["status"] == result["step_results"][0]["status"] == status
    assert result["trigger"]["outcome"] == {"code": "source_state", "message": "Edition precondition."}
    assert not result["review_state"] and result["error"] is None
    assert calls == ["read"]
    if kind == "graph":
        assert result["current_step_index"] == 2
        assert result["step_results"][1]["status"] == "skipped"
