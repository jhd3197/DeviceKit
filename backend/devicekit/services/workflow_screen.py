"""Resolve workflow phone bindings and reserve the actual screen used by a queue worker."""
from contextlib import contextmanager
from contextvars import ContextVar
import time
import uuid

from sqlalchemy.exc import IntegrityError

from devicekit.db import session_scope
from devicekit.services.run_outcomes import BlockRun, CancelRun, TERMINAL
from devicekit.models.automation import Automation, AutomationRun, ScreenReservation
from devicekit.services import phone_operations


class AssignmentConflict(ValueError):
    pass


class ScreenStopped(RuntimeError):
    pass


_current = ContextVar("workflow_screen", default=None)
_external = ContextVar("external_screen", default=None)


class ScreenUnavailable(RuntimeError):
    pass


def _connection(client, device):
    probe = getattr(client, "screen_connection", None)
    if probe is None:
        return (device, "local")
    # Current screen drivers execute over ADB. The agent's survey channel can
    # prove liveness but cannot identify the physical screen that ADB will use.
    return probe(device)


@contextmanager
def external_screen(client, device):
    """Reserve one physical screen for an operator command or an entire SDK driver flow."""
    workflow = _current.get()
    if workflow:
        workflow.use(device)
        yield lambda: workflow.connection(device)
        return
    connection = _connection(client, device)
    if not connection:
        raise ScreenUnavailable("The phone is disconnected or its identity is unavailable.")

    def verify():
        if _connection(client, device) != connection:
            raise ScreenUnavailable("The phone connection changed. Check its screen before continuing.")

    nested = _external.get()
    if nested is not None:
        if nested != (device, connection):
            raise ScreenUnavailable("A nested action requested a different phone or connection.")
        yield verify
        return
    identity = connection[0]
    owner = "external:" + uuid.uuid4().hex
    try:
        with session_scope() as s:
            if phone_operations.admission(s, lock=True)["paused"]:
                raise ScreenUnavailable("New screen actions are paused on this host.")
            s.add(ScreenReservation(screen=identity, device_id=device, run_id=owner, acquired_at=time.time()))
            s.flush()
    except IntegrityError as exc:
        raise ScreenUnavailable("The phone screen is reserved. Try again when the current action finishes.") from exc
    token = _external.set((device, connection))
    try:
        verify()
        yield verify
    finally:
        _external.reset(token)
        with session_scope() as s:
            s.query(ScreenReservation).filter_by(screen=identity, run_id=owner).delete()


def validate_targets(doc, device):
    for node in (doc.get("graph") or {}).get("nodes", []):
        if node.get("type") in ("device-fan-out", "dk.device-fan-out"):
            raise AssignmentConflict("A fan-out workflow cannot be assigned to a single phone.")
        if (node.get("config") or {}).get("device_id") not in (None, "", device):
            raise AssignmentConflict("A graph node targets a different phone.")


def assign(client, id_, workspace, device, mode, *, preview=False, profile_key=None, name=None):
    if mode not in ("auto", "fixed", "clear"):
        raise ValueError("Choose automatic, fixed or clear assignment.")
    if mode == "fixed" and (not isinstance(device, str) or not device.strip()):
        raise ValueError("Choose a connected ADB phone.")
    if name is not None and (not isinstance(name, str) or len(name.strip()) > 80):
        raise ValueError("Use a phone binding name of up to 80 characters.")
    from devicekit.models import AutomationSchedule
    from devicekit.services import phone_readiness, reader_action, workflow_dependencies
    from devicekit.workflow.ordered import editing_row
    with session_scope() as s:
        row = editing_row(s, id_) if mode == "clear" else s.get(Automation, id_)
        if not row or row.workspace_id != workspace:
            raise LookupError("Unknown workflow.")
        if mode != "clear":
            draft = row.to_dict()
            children = workflow_dependencies.collect(draft, client.get_automation)
            active = row.active_revision or {}
            docs = (draft, active, *children.values(), *(active.get("_child_revisions") or {}).values())
            required = any(reader_action.steps(doc) for doc in docs)
            checked = preview or profile_key is not None
            packages = phone_readiness.required_packages(*docs) if checked else []
            bound = (row.template_source or {}).get("device")
            candidates = [device] if mode == "fixed" else sorted(client.get_connected_devices())
            eligible = {}
            reports = {}
            unavailable = {}
            for candidate in candidates:
                if bound and bound != candidate:
                    continue
                connection = client.screen_connection(candidate)
                if not connection or connection[0] in eligible:
                    continue
                if checked:
                    report = phone_readiness.inspect(client, candidate, connection, packages, diagnostics=preview)
                    report = phone_readiness.check_versions(report, phone_readiness.version_ranges(*docs))
                    reports[candidate] = report
                    if mode == "auto" and not report["ready"]:
                        unavailable.setdefault(connection[0], (candidate, connection))
                        continue
                elif required and not client.reader_installed(candidate):
                    continue
                eligible.setdefault(connection[0], (candidate, connection))
            if preview and not eligible and len(unavailable) == 1:
                eligible = unavailable
            if len(eligible) != 1:
                raise AssignmentConflict("Several phones qualify. Select one explicitly." if eligible
                                         else "No eligible phone. Connect the target and install the required app.")
            identity, (device, connection) = next(iter(eligible.items()))
        else:
            device = None
            if preview or profile_key is not None:
                raise ValueError("Choose a phone to check its Android profile.")
        if device:
            for doc in (row.to_dict(), row.active_revision or {}):
                if (doc.get("template_source") or {}).get("device") not in (None, device):
                    raise AssignmentConflict("This template copy already has a different phone binding.")
                validate_targets(doc, device)
            if any(x.device_id != device for x in s.query(AutomationSchedule).filter_by(
                    automation_id=id_, enabled=True)):
                raise AssignmentConflict("An enabled interval targets a different phone.")
        assignment = {"device": device, "identity": identity} if device else None
        if device and (preview or profile_key is not None):
            report = reports[device]
            key = phone_readiness.review_key({**draft, "_child_revisions": children, "active_revision": active},
                                            device, connection, report)
            if preview:
                return {"device": device, "readiness": report, "fingerprint": key}
            if not report["ready"] or key != profile_key:
                raise AssignmentConflict("Phone readiness changed. Check the Android profile again.")
            assignment.update(android_user=report["android_user"], user_serial=report["user_serial"],
                              packages=packages, name=(name or "").strip() or f"Android user {report['android_user']}")
        elif device and (row.phone_assignment or {}).get("android_user") is not None:
            raise AssignmentConflict("Check readiness to replace this workflow's Android profile binding.")
        previous = row.phone_assignment or {}
        if previous.get("app_account"):
            keys = ("identity", "device", "android_user", "user_serial")
            if not assignment or any(assignment.get(k) != previous.get(k) for k in keys):
                raise AssignmentConflict("Remove the app account binding before changing its phone or Android profile.")
            assignment["app_account"] = previous["app_account"]
        if device:
            # Hardware inspection may take seconds. Re-read under a short write
            # lock so a concurrent rebind or edit cannot silently be overwritten.
            s.rollback()
            row = editing_row(s, id_)
            def lookup(key):
                child = s.get(Automation, key)
                return child.to_dict() if child else None
            if (not row or row.workspace_id != workspace or row.to_dict() != draft
                    or (row.active_revision or {}) != active or workflow_dependencies.collect(draft, lookup) != children
                    or any(x.device_id != device for x in s.query(AutomationSchedule).filter_by(
                        automation_id=id_, enabled=True))):
                raise AssignmentConflict("The workflow or its binding changed. Check it again.")
        row.phone_assignment = assignment
        return {"assignment": row.phone_assignment}


def target(doc, device):
    assignment = doc.get("phone_assignment")
    if assignment:
        if device and device != assignment["device"]:
            raise AssignmentConflict("This workflow is assigned to a different phone.")
        device = assignment["device"]
        validate_targets(doc, device)
    return device


def clear_interrupted():
    """Single-host boot reconciles runs before clearing their abandoned reservations."""
    with session_scope() as s:
        terminal = s.query(AutomationRun.id).filter(AutomationRun.status.in_(TERMINAL))
        s.query(ScreenReservation).filter(ScreenReservation.run_id.in_(terminal)).delete(synchronize_session=False)
        s.query(ScreenReservation).filter(ScreenReservation.run_id.startswith("external:")).delete(
            synchronize_session=False)


class RunScreen:
    def __init__(self, client, record, cancel):
        self.client = client
        self.record = record
        self.cancel = cancel
        self.assignment = record["trigger"].get("phone_assignment")
        self.bindings = [(record["automation_id"], self.assignment, record["trigger"].get("required_packages", []))]
        self.connections = {}
        self.held = None
        self.trace = {}
        self.may_have_acted = False

    def note(self, **fields):
        self.trace.update(fields)
        self.record["trigger"]["screen"] = self.trace.copy()
        self.client._save_run(self.record)

    def check_authorization(self, selected=None):
        from devicekit.services.run_control import Cancellation
        cancelled = self.cancel.is_set(force=True) if isinstance(self.cancel, Cancellation) else self.cancel.is_set()
        if cancelled:
            raise CancelRun()
        if selected and any((binding or {}).get("app_account") for _, binding, _ in self.bindings):
            from devicekit.services.approval_plan import builtin
            from devicekit.services import workflow_checkpoints
            from devicekit.services import reader_reminders
            kind, spec = selected
            reminder = kind == reader_reminders.ACTION and spec.get("execute") is reader_reminders.collect
            if not reminder and not builtin(self.client, *selected) and not workflow_checkpoints.is_builtin(self.client, *selected):
                self.stop_for_context("account_action_unsupported", "This action cannot verify the bound Reader account.")
        trigger = self.record["trigger"]
        if trigger.get("type") == "remote_template":
            from devicekit.template_api import verify_remote
            verified = verify_remote(trigger, self.record["started_at"], runtime=self.client, selected=selected)
            if verified:
                device, connection = verified
                if self.connections.setdefault(device, connection) != connection:
                    self.stop_for_context("phone_disconnected", "The phone reconnected during this run. Start a fresh run.")
        if trigger.get("type") == "operator_approval" or trigger.get("resume_approval"):
            from devicekit.services import workflow_approvals
            try:
                workflow_approvals.verify(self.client, self.record, selected)
            except (ValueError, LookupError, OSError) as exc:
                self.stop_for_context("approval_changed", str(exc))

    def connection(self, device, *, check_profile=True):
        current = _connection(self.client, device)
        if (not current or (self.assignment and self.assignment["identity"] != current[0])
                or self.connections.setdefault(device, current) != current):
            self.record["trigger"]["needs_review"] = self.may_have_acted
            self.note(outcome="disconnected", device=device)
            detail = " Check the phone before retrying." if self.may_have_acted else " Reconnect and start a new run."
            raise ScreenStopped("Assigned phone disconnected or its connection changed." + detail)
        if check_profile and self.held == current[0]:
            self.verify_bindings(device, current)
        return current

    def verify_bindings(self, device, connection):
        from devicekit.services.phone_readiness import inspect, check_versions
        profiles = []
        packages = set()
        for workflow_id, binding, required in self.bindings:
            stored = self.client.get_automation(workflow_id)
            if (stored or {}).get("phone_assignment") != binding:
                self.stop_for_context("assignment_changed", "The workflow's phone binding changed.")
            if binding:
                if binding["device"] != device or binding["identity"] != connection[0]:
                    self.stop_for_context("assignment_changed", "The action requested a different assigned phone.")
                if binding.get("android_user") is not None:
                    profiles.append(binding)
                    packages.update(required)
                    packages.update(binding.get("packages", []))
        if not profiles:
            return
        report = inspect(self.client, device, connection, sorted(packages))
        report = check_versions(report, self.record["trigger"].get("required_versions", {}))
        if self.trace.get("readiness") != report:
            self.note(readiness=report)
        if not report["ready"]:
            self.stop_for_context("phone_not_ready", " ".join(report["blockers"]))
        if any((b["android_user"], b["user_serial"]) != (report["android_user"], report["user_serial"])
               for b in profiles):
            self.stop_for_context("profile_changed", "Switch back to the reviewed Android user before running.")
        from devicekit.services import app_accounts
        for binding in profiles:
            try:
                app_accounts.verify(self.client, binding, connection, self.record.get("owner_scope"))
            except app_accounts.AccountChanged as exc:
                self.stop_for_context("app_account_changed", str(exc))

    def stop_for_context(self, code, message):
        self.note(outcome=code)
        if self.may_have_acted:
            self.record["trigger"]["needs_review"] = True
            self.client._save_run(self.record)
            raise ScreenStopped(message + " Check the phone before retrying.")
        raise BlockRun(code, message)

    def use(self, device):
        if self.assignment and device != self.assignment["device"]:
            raise ScreenStopped("This step would leave the assigned phone.")
        identity, _ = self.connection(device)
        if self.held == identity:
            return
        self.release()
        deadline = time.monotonic() + phone_operations.WAIT_SECONDS
        wait_deadline = time.time() + phone_operations.WAIT_SECONDS
        while True:
            if self.cancel.is_set():
                raise ScreenStopped("Run cancelled while waiting for the phone.")
            now = time.time()
            try:
                with session_scope() as s:
                    phone_operations.check(phone_operations.admission(s, lock=True),
                                          self.record["trigger"].get("admission_generation", 0))
                    s.add(ScreenReservation(screen=identity, device_id=device,
                                            run_id=self.record["id"], acquired_at=now))
                    s.flush()
            except IntegrityError:
                with session_scope() as s:
                    owner = s.get(ScreenReservation, identity)
                    other_run = s.get(AutomationRun, owner.run_id) if owner else None
                    owner_id = (other_run.id if other_run and other_run.owner_scope == self.record.get("owner_scope")
                                else "another_action") if owner else None
                if owner_id and self.trace.get("waiting_for") != owner_id:
                    self.note(state="waiting", device=device, waiting_for=owner_id, waiting_since=now,
                              wait_deadline=wait_deadline)
                if time.monotonic() >= deadline:
                    self.stop_for_context("screen_wait_timeout", "Timed out waiting for the phone screen.")
                self.cancel.wait(0.3)
                self.connection(device, check_profile=False)
                continue
            self.held = identity
            self.note(state="reserved", acquired_at=now, device=device)
            self.connection(device)
            return

    def release(self):
        if self.held:
            released = time.time()
            with session_scope() as s:
                s.query(ScreenReservation).filter_by(screen=self.held, run_id=self.record["id"]).delete()
            self.held = None
            self.note(state="released", released_at=released)


@contextmanager
def run_scope(client, record, cancel):
    owner = RunScreen(client, record, cancel)
    token = _current.set(owner)
    try:
        if record["trigger"].get("calendar"):
            from devicekit.services.workflow_calendar import start_outcome
            from devicekit.services.run_outcomes import SkipRun
            outcome = start_outcome(record["trigger"], time.time())
            if outcome:
                raise SkipRun(outcome["code"], outcome["message"])
        with session_scope() as s:
            phone_operations.check(phone_operations.admission(s), record["trigger"].get("admission_generation", 0))
        owner.check_authorization()
        plan = (record.get("trigger") or {}).get("rehearsal")
        if plan:
            from devicekit.services.rehearsal import verify
            verify(client, plan)
        for package in (record.get("trigger") or {}).get("template_packages", []):
            for kind in package["requires"]:
                registered_spec(client, kind)
        yield owner
    finally:
        try:
            owner.release()
        finally:
            _current.reset(token)


def before_children():
    owner = _current.get()
    if owner:
        if owner.assignment:
            raise ScreenStopped("A single-phone run cannot dispatch fan-out children.")
        owner.release()


def current_owner_scope():
    owner = _current.get()
    return owner.record.get("owner_scope") if owner else None


def check_current_authorization():
    owner = _current.get()
    if owner:
        owner.check_authorization()


def release_before_agent_check():
    owner = _current.get()
    if owner:
        owner.release()


def proposal_parent():
    owner = _current.get()
    if owner is None:
        raise BlockRun("workflow_required", "Start the saved workflow to propose its follow-up run.")
    owner.release()
    return owner.record


def wait(seconds):
    if seconds < 0:
        raise ValueError("Wait duration must be nonnegative.")
    owner = _current.get()
    if owner is None:
        time.sleep(seconds)
        return
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        if owner.cancel.wait(min(remaining, 1.0) if owner.held else remaining):
            raise CancelRun()
        if owner.held and time.monotonic() < deadline:
            owner.connection(owner.trace["device"], check_profile=False)


def observe_action(device, action, revision, package, **details):
    from devicekit.services.action_health import observation
    return observation(_current.get(), device, action, revision, package, **details)


def reader_guard(device):
    """Attach the reviewed account to an owned Reader activity, including its save click."""
    from devicekit.services import app_accounts
    owner = _current.get()
    if owner:
        bindings = [binding for _, binding, _ in owner.bindings if (binding or {}).get("app_account")]
        if bindings:
            connection = owner.connection(device)
            try:
                return app_accounts.guard_args(owner.client, bindings[-1], connection, owner.record.get("owner_scope"))
            except app_accounts.AccountChanged as exc:
                owner.stop_for_context("app_account_changed", str(exc))
    return []


def reserved_identity(device):
    """Identify a trial phone only inside its worker-owned screen reservation."""
    owner = _current.get()
    if owner is not None and owner.held:
        identity, _ = owner.connection(device)
        return identity if identity == owner.held else None
    return None


def bound_reader_profile(device):
    owner = _current.get()
    if owner and owner.held:
        for _, binding, _ in reversed(owner.bindings):
            if binding and binding.get("device") == device and binding.get("app_account"):
                connection = owner.connection(device)
                if owner.held == connection[0] == binding["identity"]:
                    return binding, connection
    raise BlockRun("reader_account_required","Assign a phone and bind its named Reader profile.")


def child_target(automation, requested):
    device = target(automation, requested)
    bound = (automation.get("template_source") or {}).get("device")
    if bound and device and bound != device:
        raise ScreenStopped("The child workflow is bound to another phone.")
    device = device or bound
    owner = _current.get()
    assignment = automation.get("phone_assignment")
    if owner and assignment and owner.connection(device)[0] != assignment["identity"]:
        raise ScreenStopped("The child workflow's assigned phone changed.")
    return device


@contextmanager
def child_binding(automation):
    owner = _current.get()
    if not owner:
        yield
        return
    from devicekit.services.phone_readiness import required_packages
    owner.bindings.append((automation["id"], automation.get("phone_assignment"), required_packages(automation)))
    try:
        yield
    finally:
        owner.bindings.pop()


def verified_effect(device, action, item, revision, *, temporary_draft=False):
    """Persist intent before a write and its receipt only after the caller verifies it."""
    return _track_effect(device, action, item, revision, "confirmed", temporary_draft)


def android_input(device, action):
    """A returned Android input call confirms dispatch. The app may require a separate state check."""
    return _track_effect(device, action, "Android input", 1, "acknowledged", False)


@contextmanager
def _track_effect(device, action, item, revision, success, temporary_draft):
    owner = _current.get()
    if owner is None:
        yield
        return
    if owner.record["trigger"].get("rehearsal") and not temporary_draft:
        raise BlockRun("rehearsal_write", "A rehearsal cannot start a live write.")
    owner.use(device)
    owner.check_authorization()
    trigger = owner.record["trigger"]
    effect = {"action": action, "item": item, "revision": revision, "device": device,
              "state": "started", "started_at": time.time()}
    if temporary_draft:
        effect["temporary_draft"] = True
    trigger.setdefault("effects", []).append(effect)
    owner.client._save_run(owner.record)
    owner.may_have_acted = True
    try:
        yield
        owner.connection(device)
    except Exception as exc:
        effect.update(state="unconfirmed", finished_at=time.time())
        trigger["needs_review"] = True
        owner.client._save_run(owner.record)
        raise ScreenStopped(f"Could not confirm {action} for {item}. Check the result before retrying.") from exc
    effect.update(state=success, finished_at=time.time())
    owner.client._save_run(owner.record)


@contextmanager
def step(device, kind):
    owner = _current.get()
    if not owner:
        yield
        return
    if owner.assignment and not device:
        raise ScreenStopped("The assigned phone is required for this step.")
    if not device and kind != "wait":
        raise ScreenStopped("Select a phone for this workflow step.")
    if not device or (device == "worker-check" and kind == "wait" and not owner.assignment):
        yield
        return
    owner.use(device)
    receipts_before = len(owner.record["trigger"].get("effects", []))
    can_write = kind not in ("wait", "wait_for_element", "screen_check", "assert_element", "require_capability",
                             "screenshot", "screenshot_assert", "reader_ensure_saved", "reader_check_saved",
                             "reader_mark_read", "reader_check_read", "device_health_report")
    if can_write:
        owner.may_have_acted = True
    try:
        yield
        from devicekit.services.run_limits import check_deadline
        check_deadline()
    except BlockRun as exc:
        effects = owner.record["trigger"].get("effects", [])[receipts_before:]
        if exc.code in ("run_timeout", "action_output_invalid") and can_write and not (effects and all(e["state"] == "confirmed" for e in effects)):
            owner.record["trigger"]["needs_review"] = True
            owner.client._save_run(owner.record)
        raise
    except ScreenStopped:
        raise
    except Exception as exc:
        if len(owner.record["trigger"].get("effects", [])) > receipts_before:
            owner.record["trigger"]["needs_review"] = True
            owner.client._save_run(owner.record)
            raise ScreenStopped("An action already started. Review its receipt before retrying.") from exc
        raise
    finally:
        owner.connection(device)


def registered_spec(client, kind):
    spec = client.step_type_registry().get(kind)
    owner = _current.get()
    if owner:
        packages = (owner.record.get("trigger") or {}).get("template_packages", [])
        for package in packages:
            if kind not in package["requires"]:
                continue
            expected = package["requires"][kind]
            build = package.get("installed_builds", {}).get(expected["slug"]) if expected else None
            if (spec is None or spec.get("driver") != expected
                    or (build is not None and spec.get("driver_build") != build)
                    or (expected is None and kind in getattr(client, "_ext_step_types", {}))):
                raise BlockRun("driver_changed", f"Review {kind} before running {package['slug']} release {package['release']}.")
    return spec


def execute_registered(client, spec, kind, config, device):
    """Evaluate an optional source precondition before reserving the target screen."""
    from devicekit.services.action_results import validate
    if "selector_version" in config:
        from devicekit.mixins.automation import STEP_TYPES
        from devicekit.services.selector_repairs import TYPES
        if kind in TYPES and spec is not STEP_TYPES[kind]:
            raise BlockRun("driver_changed", "The provider of this reviewed selector changed. Review its action again.")
    owner = _current.get()
    if owner:
        owner.check_authorization((kind, spec))
        # Local-account workflows can contain host preconditions or host-only steps.
        # Confirm the account on its reserved phone before those handlers touch a source.
        for _, binding, _ in owner.bindings:
            if (binding or {}).get("app_account"):
                owner.use(binding["device"])
                break
    plan = owner.record["trigger"].get("rehearsal") if owner else None
    if plan:
        from devicekit.services.rehearsal import contract
        approved = plan["handlers"].get(kind)
        if not approved or contract(spec) != approved:
            raise BlockRun("rehearsal_changed", f"Review the rehearsal handler for {kind}.")
        prepare = spec.get("prepare_rehearsal")
        execute = spec["rehearse"]
    else:
        prepare = spec.get("prepare")
        execute = spec["execute"]
    if prepare:
        config = prepare(config)
    if spec.get("execution_target") == "host":
        return validate(spec.get("output_schema"), execute(client, config, None))
    with step(device, kind):
        if owner:
            owner.check_authorization((kind, spec))
        trigger = owner.record["trigger"] if owner else {}
        expected = trigger.get("required_receipts", {}).get(kind)
        before = len(trigger.get("effects", []))
        result = validate(spec.get("output_schema"), execute(client, config, device))
        if expected:
            effects = trigger.get("effects", [])[before:]
            if len(effects) != 1 or any(effects[0].get(k) != v for k, v in expected.items()):
                trigger["needs_review"] = True
                raise BlockRun("receipt_unconfirmed", "Check the phone. The action returned without its reviewed effect receipt.")
        return result


def host_only(client, doc):
    from devicekit.services import workflow_dependencies
    from devicekit.services.rehearsal import LOGIC
    registry = client.step_type_registry()
    docs = [doc]
    if list(workflow_dependencies.references(doc)):
        try:
            docs.extend(workflow_dependencies.collect(doc, client.get_automation).values())
        except (LookupError, ValueError, AttributeError):
            return False
    for definition in docs:
        if definition.get("phone_assignment") or (definition.get("template_source") or {}).get("device"):
            return False
        graph = definition.get("graph")
        nodes = graph["nodes"] if graph else definition.get("steps") or []
        if not nodes:
            return False
        for node in nodes:
            kind = node.get("type", "")
            if (node.get("config") or {}).get("device_id"):
                return False
            if graph and kind in LOGIC:
                continue
            if graph and not kind.startswith("dk."):
                return False
            kind = kind.removeprefix("dk.") if graph else kind
            if kind != "wait" and registry.get(kind, {}).get("execution_target") != "host":
                return False
    return True
