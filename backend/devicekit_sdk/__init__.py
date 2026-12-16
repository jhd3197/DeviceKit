"""``devicekit_sdk`` — the stable façade extensions import instead of host internals
(plan 03; port of ServerKit's ``plugins_sdk``).

An extension's backend imports from here (``from devicekit_sdk import db, logger, devices,
register_step_type, ...``) and never reaches into ``devicekit.*``. The host wires itself in
at boot via :func:`set_host`; every façade call routes to the live ``Client`` composite.

Exports: ``db`` (Base + session), ``logger``, ``config``, ``broadcast``, ``devices``
(read-only fleet accessors), ``device_control`` (permission-gated adb/input),
``register_step_type``, ``register_fql_field``, ``ai`` (AI-tool binder), ``jobs``/``notify``
(plans 05/06 seams), ``permissions`` / ``require_permission``, ``devicekit_version``.
"""
import logging
from contextlib import contextmanager

from devicekit import __version__ as _DK_VERSION
from devicekit import db as _db
from devicekit.services.workflow_screen import external_screen, verified_effect
from devicekit.services.run_outcomes import BlockRun, SkipRun
from devicekit_sdk import permissions
from devicekit_sdk.permissions import PermissionDenied

require_permission = permissions.require


class ExtensionUnavailable(RuntimeError):
    """Raised when a sibling extension addressed via :func:`extension` is not installed or not
    active. A dependent should catch this and degrade gracefully — the sibling may be disabled
    at runtime (its routes 503, its API raises this) even though install-time deps were met."""


# The live host (Client composite). Set once at boot by ExtensionsMixin.init_extensions().
_host = None
# Slug currently being activated — lets register_* attribute contributions for teardown.
_current_slug = None


def set_host(client):
    global _host
    _host = client


def get_host():
    return _host


@contextmanager
def _activating(slug):
    """Scope register_* calls to ``slug`` so the host can deregister them on disable."""
    global _current_slug
    prev = _current_slug
    _current_slug = slug
    try:
        yield
    finally:
        _current_slug = prev


def devicekit_version():
    return _DK_VERSION


# --------------------------------------------------------------------------- db
class _Db:
    """Persistence seam: extensions declare models on ``db.Base`` (shared metadata) and use
    ``with db.session() as s:`` for a short-lived transactional session."""

    @property
    def Base(self):
        return _db.Base

    def session(self):
        return _db.session_scope()

    @property
    def engine(self):
        return _db.get_engine()

    def create_all(self):
        _db.create_all()


db = _Db()


def logger(name):
    """A namespaced logger for an extension (``logger(slug)``)."""
    return logging.getLogger(f"devicekit.ext.{name}")


def config(slug):
    """The extension's saved config (including secrets — this is the in-process view the
    extension needs, unlike the masked API response)."""
    if _host is None:
        return {}
    return _host.get_extension_config_raw(slug)


def broadcast(event_type, data):
    """Push an SSE event to all connected clients."""
    if _host is not None:
        _host.broadcast(event_type, data)


# ---------------------------------------------------------------------- devices
class _Devices:
    """Read-only fleet accessors."""

    def list(self):
        return _host.get_devices() if _host else []

    def get(self, device_id):
        try:
            return _host.get_device(device_id) if _host else None
        except Exception:
            return None


devices = _Devices()


class _DeviceControl:
    """Permission-gated device control (adb / input). Requires the extension to have
    declared ``device.control`` (or ``adb`` for raw shell)."""

    def __init__(self, slug, device_id):
        self._slug = slug
        self._device_id = device_id

    def tap(self, x, y):
        require_permission(self._slug, "device.control")
        with external_screen(_host, self._device_id):
            return _host.click(x, y, self._device_id)

    def press(self, key):
        require_permission(self._slug, "device.control")
        with external_screen(_host, self._device_id):
            return _host.press_action(key, self._device_id)

    def screenshot(self):
        require_permission(self._slug, "device.control")
        return _host.take_screenshot(self._device_id)

    def shell(self, command):
        require_permission(self._slug, "adb")
        with external_screen(_host, self._device_id):
            return _host.run_adb_command(f"shell {command}", device=self._device_id)

    def install_apk(self, apk_path):
        """Install (``adb install -r``) a local APK onto the device. Returns
        ``(success: bool, output: str)``. Requires ``adb`` — the app-driver provisioning
        primitive (plan 18)."""
        require_permission(self._slug, "adb")
        with external_screen(_host, self._device_id):
            return _host.install_apk(apk_path, device=self._device_id)

    def uninstall_app(self, package):
        """Uninstall a package (``adb uninstall``). Requires ``adb``. Used by the gated
        ``reprovision`` remediation (uninstall + reinstall the pinned build)."""
        require_permission(self._slug, "adb")
        with external_screen(_host, self._device_id):
            return _host.run_adb_command(["uninstall", package], device=self._device_id)

    def app_version(self, package):
        """Return the installed ``versionName`` of ``package`` (via ``dumpsys package``), or
        ``None`` if the app is not installed. Requires ``device.control`` — the cheap per-call
        read the version-adapter resolver uses to pick the right adapter per device (plan 18)."""
        import re
        require_permission(self._slug, "device.control")
        out = _host.run_adb_command(
            ["shell", "dumpsys", "package", package], device=self._device_id) or ""
        m = re.search(r"versionName=(\S+)", out)
        return m.group(1) if m else None

    def forward(self, local_port, remote="localabstract:chrome_devtools_remote"):
        """Set up an ``adb forward`` from a local TCP port to a device socket (default the
        Chrome DevTools abstract socket). Returns adb stdout. Requires ``adb``."""
        require_permission(self._slug, "adb")
        return _host.run_adb_command(
            ["forward", f"tcp:{local_port}", remote], device=self._device_id)

    def remove_forward(self, local_port):
        """Tear down a previously created ``adb forward`` for ``local_port``. Requires ``adb``."""
        require_permission(self._slug, "adb")
        return _host.run_adb_command(
            ["forward", "--remove", f"tcp:{local_port}"], device=self._device_id)


def device_control(slug, device_id):
    return _DeviceControl(slug, device_id)


# ----------------------------------------------------------- contribution points
def register_step_type(type_name, spec):
    """Register a step with execute(client, config, device_id) and optional output_schema.

    A closed JSON object schema accepts up to 64 named scalar fields, an explicit
    required list and additionalProperties=False. Use a type list for nullable
    measurements. A mismatched result blocks the run before the next step.
    """
    _host.register_step_type(type_name, spec)
    if _current_slug is not None:
        _host._track_contribution(_current_slug, "step_types", type_name)


def register_fql_field(name, spec):
    """Register a fleet-query field (tracked for teardown on disable/uninstall)."""
    _host.register_fql_field(name, spec)
    if _current_slug is not None:
        _host._track_contribution(_current_slug, "fql_fields", name)


class _AiBinder:
    """Passed to an extension's ``ai_tools`` register function; collects tools that get
    bound (namespaced ``<slug>__<name>``) into every per-device Prompture ToolRegistry.

    Tools declare whether they mutate the device via ``is_write`` (default ``True`` —
    third-party code is untrusted). Extension **write** tools are always routed through the
    host confirmation gate regardless of session mode (plan 13); read tools run free."""

    def __init__(self, slug):
        self._slug = slug

    def tool(self, func=None, *, is_write=True):
        """Register an extension AI tool. Usable bare (``@sdk.ai.tool``) or with options
        (``@sdk.ai.tool(is_write=False)`` for a read-only tool)."""
        def _register(f):
            name = getattr(f, "__name__", "tool")
            description = (f.__doc__ or "").strip() or None
            _host._register_ai_tool(self._slug, name, f, description, is_write=is_write)
            return f
        return _register(func) if func is not None else _register

    # -------------------------------------------------- LLM calls (plan 19)
    # Requires the ``llm`` permission. On the hub backend these run on the extension's
    # OWN scoped hub key (model whitelist + daily spend cap, revoked at uninstall); on
    # the direct backend they fall back to the host's Prompture config with a warning.

    def ask(self, prompt, model=None, system_prompt=None):
        """One-shot LLM call. Returns the model's text response."""
        require_permission(self._slug, "llm")
        return _host.extension_ai_ask(
            self._slug, prompt, model=model, system_prompt=system_prompt)

    def conversation(self, model=None, system_prompt=None):
        """A multi-turn Prompture ``Conversation`` on this extension's credentials."""
        require_permission(self._slug, "llm")
        return _host.extension_ai_conversation(
            self._slug, model=model, system_prompt=system_prompt)


def ai(slug):
    return _AiBinder(slug)


# --------------------------------------------------- sibling extensions (plan 17)
class _ExtensionClient:
    """Thin client for a sibling extension's ``provides`` surface. Attribute access returns a
    callable that dispatches **in-process** to the sibling's registered method — resolved fresh
    on every call and gated on the sibling being *active* at that moment, so a runtime disable
    surfaces as :class:`ExtensionUnavailable` instead of a stale reference or a mystery 503.
    Not a raw import of the sibling's module: internals stay private and the status guard is
    honoured."""

    def __init__(self, slug):
        self._slug = slug

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        slug = self._slug

        def _invoke(*args, **kwargs):
            if _host is None:
                raise ExtensionUnavailable("extension host is not ready")
            return _host.invoke_extension_api(slug, name, args, kwargs)

        _invoke.__name__ = name
        return _invoke

    def available(self):
        """True if the sibling is installed and active right now (a cheap pre-check so a
        dependent can branch without catching :class:`ExtensionUnavailable`)."""
        if _host is None:
            return False
        row = _host.get_extension(self._slug)
        return bool(row and row.get("status") == "active")


def extension(slug):
    """Return a thin client for a sibling extension's :func:`provides` surface (plan 17).
    Calls dispatch in-process and raise :class:`ExtensionUnavailable` if the sibling is not
    installed/active. Declare the dependency with the ``requires_extensions`` manifest key so
    install refuses when the sibling is absent."""
    return _ExtensionClient(slug)


class _ProvidesBinder:
    """Passed to an extension's ``provides`` register function; collects the curated set of
    callables that siblings may invoke via :func:`extension`. Registration is scoped to the
    current slug (like AI tools), so disable/uninstall tears the surface down."""

    def __init__(self, slug):
        self._slug = slug

    def method(self, func=None, *, name=None):
        """Register a sibling-callable method. Usable bare (``api.method(fetch)``) or with an
        explicit name (``api.method(fetch, name="get")``)."""
        def _register(f):
            n = name or getattr(f, "__name__", "method")
            _host._register_extension_api(self._slug, n, f)
            return f
        return _register(func) if func is not None else _register


def provides(slug):
    return _ProvidesBinder(slug)


# --------------------------------------------------------------------------- jobs
class _Jobs:
    """Background-work seam (plan 05). Extensions enqueue durable work, register their own
    job kinds, and declare periodic schedules — all riding the host's unified job system.

    Handlers and schedules registered during activation are tracked against the current
    slug so ``disable``/``uninstall`` can tear them down (schedules pause as a set via the
    host's ``pause_jobs``)."""

    def enqueue(self, kind, payload=None, max_attempts=3, priority=0, delay_ms=0,
                owner_type=None, owner_id=None):
        return _host.enqueue_job(
            kind, payload=payload, max_attempts=max_attempts, priority=priority,
            delay_ms=delay_ms, owner_type=owner_type, owner_id=owner_id)

    def register(self, kind, handler, replace=True):
        """Register a ``kind → handler(job_dict) -> result`` mapping (tracked for teardown)."""
        _host.register_job_kind(kind, handler, replace=replace)
        if _current_slug is not None:
            _host._track_contribution(_current_slug, "job_kinds", kind)

    def schedule(self, name, kind, interval_seconds=None, cron=None, payload=None,
                 max_attempts=1, startup_delay_seconds=0):
        """Idempotently declare a periodic schedule owned by this extension so the host can
        pause/resume every schedule for the extension together on disable/enable."""
        return _host.ensure_scheduled_job(
            name, kind, interval_seconds=interval_seconds, cron=cron, payload=payload,
            max_attempts=max_attempts, startup_delay_seconds=startup_delay_seconds,
            owner_type="extension", owner_id=_current_slug)

    def get(self, job_id):
        return _host.get_job(job_id)

    def list(self, **kwargs):
        return _host.list_jobs(**kwargs)


jobs = _Jobs()


# ------------------------------------------------------------------- notify
class _Notify:
    """Notification-bus seam (plan 06). Extensions emit fleet events through the host's
    unified notification bus and can register their own catalog entries — a Slack/Discord
    notifier is a natural extension. In-app delivery is immediate (SSE); webhook/email ride
    the queue when configured."""

    def send(self, event_key, data=None, recipient="default", subject_type=None,
             subject_id=None, severity=None):
        if _host is None:
            return None
        return _host.notify_event(
            event_key, data=data, recipient=recipient, subject_type=subject_type,
            subject_id=subject_id, severity=severity)

    def register_event(self, event_key, title, severity="info", category="general",
                       body="", deep_link=""):
        """Register a catalog entry so ``send`` renders it (tracked for teardown on
        disable/uninstall)."""
        if _host is None:
            return None
        result = _host.register_notification_event(
            event_key, title, severity=severity, category=category, body=body,
            deep_link=deep_link)
        if _current_slug is not None:
            _host._track_contribution(_current_slug, "notification_events", event_key)
        return result


notify = _Notify()

# App-driver framework (plan 18): provisioning + version adapters + policy. Imported last so
# the submodule sees a fully-populated devicekit_sdk namespace (it uses ``db``/``device_control``
# lazily inside functions, so the partial-module cache during this import is safe).
from devicekit_sdk import appdriver  # noqa: E402
from devicekit_sdk.state_action import StateAction, Observation, LayoutChanged

__all__ = [
    "set_host", "get_host", "devicekit_version",
    "db", "logger", "config", "broadcast",
    "devices", "device_control",
    "register_step_type", "register_fql_field", "ai",
    "extension", "provides", "ExtensionUnavailable",
    "jobs", "notify",
    "permissions", "require_permission", "PermissionDenied",
    "appdriver", "BlockRun", "SkipRun", "verified_effect", "StateAction", "Observation", "LayoutChanged",
]
