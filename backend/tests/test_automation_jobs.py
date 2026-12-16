"""Automations run on the job system: execute enqueues a run job, the handler drives the
step loop to completion, a queued run can be cancelled, and a run interrupted by a restart
reconciles to a coherent 'failed' status instead of vanishing (plan 05).

Uses ``wait`` steps only, so no real device is needed; the consumer is driven synchronously.
"""
import pytest

from devicekit.mixins.automation import AutomationMixin
from devicekit.mixins.jobs import JobsMixin
from devicekit.jobs import registry
from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG, QUEUE_CONFIG
from devicekit.jobs.consumer import JobConsumer
from devicekit.queue_bus.service import QueueBusService


class _App(AutomationMixin, JobsMixin):
    """Automation + jobs composite with a no-op broadcast (no SSE transport in tests)."""

    def __init__(self):
        self.events = []

    def broadcast(self, event_type, data):
        self.events.append((event_type, data.get("event")))


@pytest.fixture(autouse=True)
def _clean_registry():
    registry.clear()
    yield
    registry.clear()


def _wait_steps():
    return [
        {"id": "s1", "type": "wait", "label": "w1", "config": {"delay": 1}},
        {"id": "s2", "type": "wait", "label": "w2", "config": {"delay": 1}},
    ]


def _drain(consumer):
    msgs = QueueBusService.receive(
        GROUP_SLUG, QUEUE_SLUG,
        visibility_timeout_ms=QUEUE_CONFIG["visibility_timeout_ms"], max_messages=10)
    for m in msgs:
        consumer.process_message(m)
    return len(msgs)


def test_execute_enqueues_and_runs_to_completion(fresh_db):
    app = _App()
    app.init_jobs()
    a = app.create_automation("Flow", steps=_wait_steps())

    run = app.execute_automation(a["id"], "serial-1")
    assert run["status"] == "queued"
    # A run job was enqueued for it.
    jobs = app.list_jobs(kind="automation.run")
    assert len(jobs) == 1
    assert jobs[0]["owner_id"] == run["id"]

    consumer = JobConsumer(emit=app._emit_job_event)
    assert _drain(consumer) == 1

    got = app.get_automation_run(run["id"])
    assert got["status"] == "completed"
    assert got["completed_steps"] == 2
    # Job succeeded and broadcast a transition.
    assert app.list_jobs(status="succeeded")
    assert ("job", "job.succeeded") in app.events


def test_unknown_step_fails_the_run(fresh_db):
    app = _App()
    app.init_jobs()
    a = app.create_automation("Bad", steps=[
        {"id": "s1", "type": "does_not_exist", "label": "x", "config": {}},
    ])
    run = app.execute_automation(a["id"], "serial-1")
    consumer = JobConsumer()
    _drain(consumer)
    got = app.get_automation_run(run["id"])
    assert got["status"] == "failed"
    assert got["error"]


def test_cancel_queued_run(fresh_db):
    app = _App()
    app.init_jobs()
    a = app.create_automation("Flow", steps=_wait_steps())
    run = app.execute_automation(a["id"], "serial-1")

    assert app.cancel_automation_run(run["id"]) is True
    assert app.get_automation_run(run["id"])["status"] == "cancelled"
    # The consumer must skip the cancelled run's message.
    consumer = JobConsumer()
    _drain(consumer)
    assert app.get_automation_run(run["id"])["status"] == "cancelled"


@pytest.mark.parametrize("graph", [None, {"version": 1, "meta": {}, "edges": [],
                                        "nodes": [{"id": "w", "type": "dk.wait", "config": {"delay": 1}}]}])
def test_queue_publication_failure_rolls_back_history_and_job(graph, fresh_db, monkeypatch):
    from devicekit.mixins.workflow import WorkflowMixin
    class WithGraphs(_App, WorkflowMixin):
        pass
    host = WithGraphs()
    host.init_jobs()
    flow = host.create_automation("Atomic", graph=graph, steps=_wait_steps())
    def fail(*args, **kwargs):
        raise RuntimeError("Cannot publish")
    with monkeypatch.context() as patch:
        patch.setattr(QueueBusService, "send", fail)
        with pytest.raises(RuntimeError, match="Cannot publish"):
            host.execute_automation(flow["id"], "sample")
    assert host.list_automation_runs() == []
    assert host.list_jobs() == []
    run = host.execute_automation(flow["id"], "sample")
    assert _drain(JobConsumer()) == 1
    assert host.get_automation_run(run["id"])["status"] == "completed"


def test_fresh_unclaimed_run_survives_restart(fresh_db, restart):
    from devicekit.jobs.service import JobService
    app = _App()
    app.init_jobs()
    a = app.create_automation("Flow", steps=_wait_steps())
    run = app.execute_automation(a["id"], "serial-1")
    restart(fresh_db)
    reloaded = _App()
    reloaded.init_jobs()
    assert JobService.reconcile_interrupted() == 0
    assert reloaded.reconcile_interrupted_runs() == 0
    _drain(JobConsumer())
    assert reloaded.get_automation_run(run["id"])["status"] == "completed"


def test_claimed_and_expired_runs_never_resume(fresh_db):
    from datetime import timedelta
    from devicekit.db import session_scope
    from devicekit.jobs.service import Job, JobService
    app = _App()
    app.init_jobs()
    a = app.create_automation("Flow", steps=_wait_steps())
    runs = [app.execute_automation(a["id"], "serial-1") for _ in range(2)]
    with session_scope() as s:
        s.query(Job).filter_by(owner_id=runs[0]["id"]).one().attempts = 1
        s.query(Job).filter_by(owner_id=runs[1]["id"]).one().created_at -= timedelta(minutes=16)
    assert JobService.reconcile_interrupted() == 2
    assert app.reconcile_interrupted_runs() == 2
    _drain(JobConsumer())
    for run in runs:
        got = app.get_automation_run(run["id"])
        assert got["status"] == "failed" and got["trigger"]["needs_review"]


def test_schedule_tick_enqueues_run(fresh_db):
    app = _App()
    app.init_jobs()
    a = app.create_automation("Nightly", steps=_wait_steps())
    from devicekit.db import session_scope
    from devicekit.models import AutomationSchedule
    schedule = app.create_schedule(a["id"], "serial-1", interval_minutes=1, enabled=True)
    with session_scope() as session:
        session.get(AutomationSchedule, schedule["id"]).next_run_at = 1

    fired = app.run_due_automation_schedules()
    assert fired == 1
    # A run record + its automation.run job now exist.
    runs = app.list_automation_runs(automation_id=a["id"])
    assert len(runs) == 1
    assert app.list_jobs(kind="automation.run")

    # And the whole thing drains to completion.
    consumer = JobConsumer()
    _drain(consumer)
    assert app.get_automation_run(runs[0]["id"])["status"] == "completed"


def test_interval_admission_rolls_back_clock_and_run_together(fresh_db, monkeypatch):
    import time
    from devicekit.db import session_scope
    from devicekit.jobs.service import JobService
    from devicekit.models import AutomationSchedule

    app = _App()
    app.init_jobs()
    a = app.create_automation("Interval", steps=_wait_steps())
    schedule = app.create_schedule(a["id"], "serial-1", interval_minutes=10, enabled=True)
    due = time.time() - 120
    with session_scope() as session:
        session.get(AutomationSchedule, schedule["id"]).next_run_at = due

    def interrupt(*args, **kwargs):
        raise RuntimeError("queue unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(JobService, "enqueue", interrupt)
        assert app.run_due_automation_schedules() == 0
    assert not app.list_automation_runs(automation_id=a["id"])
    assert app.get_schedule(schedule["id"])["next_run_at"] == due
    assert app.run_due_automation_schedules() == 1
    assert app.run_due_automation_schedules() == 0
    assert app.list_automation_runs(automation_id=a["id"])[0]["trigger"]["planned_at"] == due


@pytest.mark.parametrize("graph", [False, True])
def test_job_cancellation_wakes_delay_and_blocks_duplicate_handler_claim(fresh_db, graph):
    from concurrent.futures import ThreadPoolExecutor
    import time
    from devicekit.jobs.service import JobService, RetryConflict
    from devicekit.mixins.workflow import WorkflowMixin
    from devicekit.models.automation import ScreenReservation
    from devicekit.db import session_scope
    class Host(_App, WorkflowMixin):
        pass
    host = Host()
    host.init_jobs()
    steps = [{"id":"waiting", "type":"wait", "config":{"delay":30000}},
             {"id":"later", "type":"wait", "config":{"delay":1}}]
    doc = {"version":1,"nodes":[{**s,"type":"dk.wait"} for s in steps],
           "edges":[{"id":"e","source":"waiting","target":"later"}]}
    flow = host.create_automation("Interrupt delay", steps=[] if graph else steps, graph=doc if graph else None)
    run = host.execute_automation(flow["id"], None)
    job, = JobService.list(owner_type="automation_run", owner_id=run["id"])
    with ThreadPoolExecutor(max_workers=1) as pool:
        finished = pool.submit(_drain, JobConsumer())
        deadline = time.monotonic()+5
        while host.get_automation_run(run["id"])["status"] != "running":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        # Simulate a second worker directly receiving stale job data.
        message = JobService.get(job["id"])
        duplicate = host._job_run_graph(message) if graph else host._job_run_automation(message)
        assert duplicate == {"skipped":"running"}
        # This is the Jobs API path, independent of the worker's in-memory event.
        host.cancel_job(job["id"])
        assert finished.result(timeout=4) == 1
    record = host.get_automation_run(run["id"])
    assert record["status"] == "cancelled" and record["cancel_requested_at"]
    assert not any(s["step_id"] == "later" and s["status"] == "completed" for s in record["step_results"])
    assert JobService.get(job["id"])["status"] == "cancelled"
    with pytest.raises(RetryConflict, match="fresh run"):
        JobService.retry(job["id"])
    with session_scope() as s:
        assert s.query(ScreenReservation).count() == 0


def test_job_cancel_before_pickup_finishes_run_in_same_transaction(fresh_db):
    app = _App()
    app.init_jobs()
    flow = app.create_automation("Waiting", steps=_wait_steps())
    run = app.execute_automation(flow["id"], None)
    job, = app.list_jobs(owner_type="automation_run", owner_id=run["id"])
    app.cancel_job(job["id"])
    assert app.get_automation_run(run["id"])["status"] == "cancelled"
    _drain(JobConsumer())
    assert app.get_automation_run(run["id"])["completed_steps"] == 0
