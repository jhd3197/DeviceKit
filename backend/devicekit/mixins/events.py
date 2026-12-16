"""Server-Sent Events broadcast infrastructure.

Real-time in DeviceKit is SSE (no Socket.IO/WebSockets). This mixin owns the connected
client registry and the fan-out helper. It used to live as a closure inside
``api_app()``; lifting it onto the client lets any mixin push events
(``self.broadcast(...)``) and lets the ``events`` blueprint own only the HTTP route.
"""
import json
import queue
import threading

from devicekit.jobs.visibility import allowed_scopes

_SETUP_LOCK = threading.Lock()
_FEATURES = {
    "alert":"metrics", "notification":"notifications", "backup":"settings", "onboarding":"devices",
    "ota":"agents", "agent_plugin":"agents", "agent_enrolled":"agents", "pipeline_test":"automations",
    "pipeline_build":"automations", "pending_action":"commands", "pending_action_resolved":"commands",
    "bulk_action_complete":"devices", "policy":"devices", "stream_viewer":"devices",
}


def _visible(principal, event_type, scope):
    if not principal:
        return False
    if event_type in ("job", "automation_run"):
        return scope in allowed_scopes(principal, "read")
    if event_type == "notification" and scope is not None:
        recipient = "workspace:" + principal.workspace_id if principal.workspace_id else "default"
        if scope != recipient:
            return False
    feature = "devices" if event_type.startswith("device_") else _FEATURES.get(event_type)
    return principal.is_admin or bool(feature and principal.can(feature, "read"))


class EventsMixin:
    """SSE client registry + broadcast helper, shared across the app."""

    def _ensure_sse(self):
        # Lazy init so the mixin needs no cooperative __init__. Single-process app,
        # so a plain list + lock is enough.
        with _SETUP_LOCK:
            if not hasattr(self, '_sse_clients'):
                self._sse_clients = {}
                self._sse_lock = threading.Lock()

    def broadcast(self, event_type, data):
        scope = None
        if event_type == "notification":
            scope = data.get("recipient", "default")
        self.broadcast_scoped(event_type, data, scope)

    def broadcast_scoped(self, event_type, data, scope):
        self._ensure_sse()
        msg = f"event: {event_type}\ndata: {json.dumps(data)}\n\n"
        with self._sse_lock:
            dead = []
            for q, principal in self._sse_clients.items():
                if not _visible(principal, event_type, scope):
                    continue
                try:
                    q.put_nowait((event_type, scope, msg))
                except queue.Full:
                    dead.append(q)
            for q in dead:
                del self._sse_clients[q]

    def sse_stream(self, principal, refresh=None):
        """Register a new client queue and return an SSE generator for it."""
        self._ensure_sse()
        client_queue = queue.Queue(maxsize=100)
        def _gen():
            with self._sse_lock:
                self._sse_clients[client_queue] = principal
            try:
                yield "event: connected\ndata: {}\n\n"
                while True:
                    try:
                        event = client_queue.get(timeout=15)
                    except queue.Empty:
                        event = None
                    current = refresh() if refresh else principal
                    if (not current or current.kind != principal.kind or current.user_id != principal.user_id
                            or current.api_key_id != principal.api_key_id or current.workspace_id != principal.workspace_id):
                        return
                    with self._sse_lock:
                        if client_queue not in self._sse_clients:
                            return
                        self._sse_clients[client_queue] = current
                    if event is None:
                        yield ": keepalive\n\n"
                    elif _visible(current, event[0], event[1]):
                        yield event[2]
            finally:
                with self._sse_lock:
                    self._sse_clients.pop(client_queue, None)

        return _gen()
