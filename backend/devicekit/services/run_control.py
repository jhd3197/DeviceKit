"""Claim an unstarted run once and observe cancellation across worker instances."""
from threading import Event
import time

from devicekit.db import lock_for_edit, session_scope
from devicekit.models import AutomationRun


def claim(run_id, continuation=None):
    with session_scope() as s:
        row = lock_for_edit(s, s.query(AutomationRun).filter_by(id=run_id)).one_or_none()
        if not row:
            return None, False
        resume = (row.trigger or {}).get("resume_approval")
        if row.status != "queued" or row.cancel_requested_at is not None or resume != continuation:
            return row.to_dict(), False
        row.status = "running"
        return row.to_dict(), True


def request(session, run_id, *, orphaned=False):
    row = session.query(AutomationRun).filter_by(id=run_id).with_for_update().one_or_none()
    if not row or row.status not in ("queued", "running"):
        return False
    row.cancel_requested_at = row.cancel_requested_at or time.time()
    if row.status == "queued" or orphaned:
        row.status = "cancelled"
        row.finished_at = row.cancel_requested_at
    return True


class Cancellation:
    """Event-compatible signal with a durable check before effects and during waits."""
    def __init__(self, run_id):
        self.run_id = run_id
        self.event = Event()
        self.next_check = 0

    def set(self):
        self.event.set()

    def is_set(self, *, force=False):
        from devicekit.services.run_limits import check_deadline
        check_deadline()
        if not self.event.is_set() and (force or time.monotonic() >= self.next_check):
            with session_scope() as s:
                row = s.query(AutomationRun.cancel_requested_at, AutomationRun.status).filter_by(id=self.run_id).one_or_none()
                if row is None or row.cancel_requested_at is not None or row.status == "cancelled":
                    self.event.set()
            self.next_check = time.monotonic() + 0.25
        return self.event.is_set()

    def wait(self, timeout=None):
        deadline = time.monotonic() + timeout if timeout is not None else None
        while not self.is_set():
            remaining = deadline - time.monotonic() if deadline is not None else 0.25
            if remaining <= 0:
                return False
            self.event.wait(min(remaining, 0.25))
        return True
