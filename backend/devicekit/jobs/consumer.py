"""The generic job consumer — the worker that runs every enqueued Job (port of ServerKit's
``jobs/consumer.py``, with bounded concurrency added).

A daemon thread polls the ``devicekit-system/jobs`` queue; the per-message work is delegated
to the handler registered for the job's ``kind``. Retry / backoff / dead-lettering come from
the Queue Bus; this consumer maps the queue outcome back onto the Job row.

ServerKit ran handlers inline in the poll loop (serial). DeviceKit automations run for
minutes and must not block schedule ticks or other jobs, so claimed messages are dispatched
to a small ``ThreadPoolExecutor`` and the consumer only claims as many as there are free
worker slots — bounded parallelism, no unbounded thread spawning. ``session_scope`` is plain
SQLAlchemy, so no Flask app context is needed on the worker threads.
"""
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from devicekit.db import lock_for_edit, session_scope
from devicekit.jobs import registry
from devicekit.jobs.models import Job
from devicekit.queue_bus.models import QueueMessage
from devicekit.jobs.service import GROUP_SLUG, QUEUE_SLUG, QUEUE_CONFIG
from devicekit.queue_bus.service import QueueBusService

logger = logging.getLogger(__name__)


class JobConsumer:
    """Polls the queue bus for job messages and runs each via its handler."""

    def __init__(self, poll_interval_seconds=1, batch_size=5, max_workers=4, emit=None):
        self.running = False
        self.poll_interval_seconds = poll_interval_seconds
        self.batch_size = batch_size
        self.max_workers = max_workers
        self._emit = emit
        self._executor = None
        self._inflight = 0
        self._inflight_lock = threading.Lock()
        self._thread = None
        self._dispatch_lock = threading.Lock()
        self._stop = threading.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self):
        with self._dispatch_lock:
            if self.running:
                return
            QueueBusService.ensure_queue(GROUP_SLUG, QUEUE_SLUG, config=QUEUE_CONFIG)
            self._executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="job-worker")
            self._stop = threading.Event()
            self.running = True
            self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True, name="job-consumer")
            self._thread.start()
        logger.info("Job consumer started (max_workers=%d)", self.max_workers)

    def stop(self, *, wait=False):
        with self._dispatch_lock:
            if not self.running:
                return
            self.running = False
            self._stop.set()
            executor, thread = self._executor, self._thread
            self._executor = None
        if thread is not threading.current_thread():
            thread.join()
        executor.shutdown(wait=wait)

    def _run(self, stop):
        while not stop.is_set():
            try:
                self.poll_once(stop)
            except Exception as e:  # pragma: no cover - defensive
                logger.error(f"Job consumer error: {e}")
            stop.wait(self.poll_interval_seconds)

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------
    def poll_once(self, stop=None):
        """Claim up to the number of free worker slots and dispatch each to the pool."""
        with self._dispatch_lock:
            if self._executor is None or (stop is not None and stop.is_set()):
                return 0
            return self._dispatch()

    def _dispatch(self):
        # Reclaim any in-flight message whose visibility deadline lapsed (a worker that died
        # without taking the process down) so it can be redelivered.
        try:
            QueueBusService.reap_expired(GROUP_SLUG, QUEUE_SLUG)
        except Exception:
            pass
        with self._inflight_lock:
            free = self.max_workers - self._inflight
        if free <= 0:
            return 0
        messages = QueueBusService.receive(
            GROUP_SLUG, QUEUE_SLUG,
            visibility_timeout_ms=QUEUE_CONFIG["visibility_timeout_ms"],
            max_messages=min(self.batch_size, free),
        )
        for message in messages:
            with self._inflight_lock:
                self._inflight += 1
            self._executor.submit(self._worker, message)
        return len(messages)

    def _worker(self, message):
        try:
            self.process_message(message)
        except Exception as e:  # pragma: no cover - per-message isolation
            logger.error(f"Job message {message.get('id')} crashed a worker: {e}")
        finally:
            with self._inflight_lock:
                self._inflight -= 1

    # ------------------------------------------------------------------
    # Message processing (test-callable synchronously)
    # ------------------------------------------------------------------
    def process_message(self, message):
        """Run one job. Safe to call directly (the test-suite does)."""
        payload = message.get("payload") or {}
        job_id = payload.get("job_id")
        if not job_id:
            QueueBusService.complete(GROUP_SLUG, QUEUE_SLUG, message["id"])
            return

        with session_scope() as s:
            job = lock_for_edit(s, s.query(Job).filter_by(id=job_id)).one_or_none()
            if (not job or job.status in Job.TERMINAL_STATUSES
                    or job.queue_message_id not in (None, message["id"])):
                QueueBusService.complete(GROUP_SLUG, QUEUE_SLUG, message["id"], session=s)
                return
            delivery = s.get(QueueMessage, message["id"])
            if (job.status != Job.STATUS_PENDING or delivery is None
                    or delivery.status != QueueMessage.STATUS_IN_FLIGHT or delivery.attempts != message.get("attempts")):
                return
            kind = job.kind
            handler = registry.get(kind)
            if handler is None:
                job.status = Job.STATUS_FAILED
                job.error_message = f"No handler registered for kind {kind!r}"
                job.completed_at = datetime.utcnow()
                QueueBusService.complete(GROUP_SLUG, QUEUE_SLUG, message["id"], session=s)
            else:
                job.status = Job.STATUS_RUNNING
                job.started_at = job.started_at or datetime.utcnow()
                job.attempts = delivery.attempts
                job.queue_message_id = delivery.id
            job_dict = job.to_dict(include_payload=True)

        if handler is None:
            self._emit_event("job.failed", job_dict)
            return
        self._emit_event("job.running", job_dict)

        try:
            result = handler(job_dict)
        except Exception as e:
            logger.error(f"Job {job_id} ({kind}) failed: {e}")
            self._fail(job_id, message, str(e))
            return

        # Persist the known outcome before acknowledging. If the acknowledgement
        # fails, redelivery sees the terminal row and only acknowledges the pointer.
        emitted = None
        with session_scope() as s:
            job = lock_for_edit(s, s.query(Job).filter_by(id=job_id)).one_or_none()
            if job and job.queue_message_id == message["id"]:
                if job.status == Job.STATUS_RUNNING:
                    job.set_result(result)
                    job.status = Job.STATUS_SUCCEEDED
                    job.completed_at = datetime.utcnow()
                    job.error_message = None
                    emitted = job.to_dict(include_payload=True)
                elif job.status == Job.STATUS_CANCELLED and job.completed_at is None:
                    job.completed_at = datetime.utcnow()
        if emitted:
            self._emit_event("job.succeeded", emitted)
        QueueBusService.complete(GROUP_SLUG, QUEUE_SLUG, message["id"])

    def _fail(self, job_id, message, error):
        with session_scope() as s:
            job = lock_for_edit(s, s.query(Job).filter_by(id=job_id)).one_or_none()
            if not job or job.queue_message_id != message["id"] or job.status != Job.STATUS_RUNNING:
                if job and job.queue_message_id == message["id"] and job.status == Job.STATUS_CANCELLED and job.completed_at is None:
                    job.completed_at = datetime.utcnow()
                QueueBusService.complete(GROUP_SLUG, QUEUE_SLUG, message["id"], session=s)
                return
            outcome = QueueBusService.fail(GROUP_SLUG, QUEUE_SLUG, message["id"],
                                           error_message=(error or "")[:500], session=s)
            job.error_message = (error or "")[:2000]
            if outcome["status"] == "dead_letter":
                job.status = Job.STATUS_FAILED
                job.completed_at = datetime.utcnow()
                terminal = True
            else:
                # The queue will redeliver after a backoff; reflect that as pending.
                job.status = Job.STATUS_PENDING
                terminal = False
            emitted = job.to_dict(include_payload=True)
        if terminal:
            self._emit_event("job.failed", emitted)

    def _emit_event(self, event_type, job_dict):
        if self._emit is None:
            return
        try:
            self._emit(event_type, job_dict)
        except Exception:  # pragma: no cover - observability must never break a job
            pass
