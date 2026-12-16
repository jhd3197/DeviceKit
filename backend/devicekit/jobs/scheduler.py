"""The single periodic ticker that replaces the per-domain scheduler threads (port of
ServerKit's ``jobs/scheduler.py``).

It wakes on a short interval, finds due ``ScheduledJob`` rows, and enqueues a Job for each
(advancing ``next_run_at``). All cadence lives in the DB, so adding or disabling a periodic
task is a row change, not a new daemon thread. ``session_scope`` is plain SQLAlchemy — no
Flask app context needed.
"""
import logging
import threading

from devicekit.jobs.service import ScheduledJobService

logger = logging.getLogger(__name__)


class JobScheduler:
    def __init__(self, tick_seconds=15):
        self.running = False
        self.tick_seconds = tick_seconds
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def start(self):
        with self._lock:
            if self.running:
                return
            self.running = True
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True, name="job-scheduler")
            self._thread.start()
        logger.info("Job scheduler started")

    def stop(self):
        with self._lock:
            self.running = False
            self._stop.set()
            thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join()

    def _run(self, stop):
        while not stop.is_set():
            try:
                self.tick()
            except Exception as e:  # pragma: no cover - defensive
                logger.error(f"Job scheduler error: {e}")
            stop.wait(self.tick_seconds)

    def tick(self):
        """Enqueue all due schedules. Returns the number fired. Test-callable."""
        fired = 0
        for scheduled in ScheduledJobService.due():
            try:
                if ScheduledJobService.fire(scheduled["id"], require_due=True):
                    fired += 1
            except Exception as e:
                logger.error(f"Failed to fire scheduled job {scheduled.get('name')}: {e}")
                # The transaction rolled back. Retry this occurrence on a later tick.
        return fired
