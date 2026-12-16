"""A separate, opt-in template API. No dashboard routes, proxies or job consumers."""
import hashlib
import hmac
import json
import logging
import re
import threading
import time
import uuid
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from template_policy import current_client

from devicekit.db import session_scope
from devicekit.jobs.service import JobService
from devicekit.models import AutomationRun, InstalledExtension
from devicekit.models.setting import Setting
from devicekit.services import phone_operations, remote_packages, workflow_dependencies
from devicekit.services.run_outcomes import BlockRun
from devicekit.services.template_steps import CHANNEL, EDITION, SLUG, check_remote_steps

logger = logging.getLogger(__name__)


def _whatsapp(s, *, edition=False, revision=1):
    ext = s.get(InstalledExtension, "devicekit-whatsapp")
    if not ext or ext.status != "active" or ext.source != "builtin":
        raise ValueError("Enable the bundled WhatsApp extension first.")
    from devicekit.extension_manifest import version_satisfies
    minimum = "1.4.0" if edition else {1:"1.1.0", 2:"1.2.0", 3:"1.5.0"}[revision]
    if not version_satisfies(ext.version, minimum=minimum):
        raise ValueError(f"Update the bundled WhatsApp driver to {minimum} or later for this template.")
    cfg = ext.config
    if not cfg.get("feed_url") or (not edition and not cfg.get("channel_name")):
        raise ValueError("Configure the feed and, for channel rehearsals, its destination first.")
    # A changed destination, feed, app or driver needs local re-approval.
    binding = [ext.sha256, cfg.get("package"), cfg.get("feed_url"), cfg.get("channel_name")]
    if revision >= 2:
        # A configuration write, including a credential rotation, needs fresh local review.
        binding.extend([ext.updated_at, cfg.get("timezone") or "America/Caracas"])
    return cfg, hashlib.sha256(json.dumps(binding).encode()).hexdigest()


def approval(name, document, device=None):
    from devicekit.services import run_limits
    if (not isinstance(document, dict) or document.get("graph") is not None
            or set(document) - {"name", "description", "tags", "steps", "graph", "workspace_id", "has_webhook",
                                "execution_limits"}
            or document.get("has_webhook") or document.get("workspace_id")):
        raise ValueError("Only standalone linear templates with no triggers are supported.")
    steps = document.get("steps")
    binding = None
    dry = check_remote_steps(steps)
    edition = steps[0]["type"] == EDITION
    if dry or edition:
        with session_scope() as s:
            cfg, binding = _whatsapp(s, edition=edition, revision=2 if edition else 3)
            if dry:
                device = device or cfg.get("device_id")
    if edition and device is not None:
        raise ValueError("The edition check runs on the host. Omit --device.")
    if not edition and (not isinstance(device, str) or not device.strip()):
        raise ValueError("Use --device to bind an exact device serial.")
    if not SLUG.fullmatch(name):
        raise ValueError("Invalid template name.")
    grant = {"id": str(uuid.uuid4()), "device": device.strip() if device else None, "steps": steps, "binding": binding}
    if binding:
        grant["binding_revision"] = 2 if edition else 3
    if document.get("execution_limits") is not None:
        grant["execution_limits"] = run_limits.policy(document["execution_limits"])
    return grant


def _daily_window(cfg):
    """Avoid competing with the daily driver, including five minutes of margin."""
    if not cfg.get("daily_enabled"):
        return False
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    zone = cfg.get("timezone") or "America/Caracas"
    try:
        tz = ZoneInfo(zone)
    except ZoneInfoNotFoundError:
        from dateutil.tz import gettz
        tz = gettz(zone)
        if tz is None:
            raise ValueError("Unknown schedule timezone")
    now = datetime.now(tz)
    h, m = map(int, (cfg.get("send_time") or "07:00").split(":"))
    offset = ((now.hour - h) * 60 + now.minute - m + 5) % 1440
    return offset <= max(0, int(cfg.get("catch_up_minutes") or 120)) + 10


def _response(data, status=200):
    return JSONResponse(data, status, headers={"Cache-Control": "no-store"})


def _error(code, status):
    return _response({"error": code}, status)


def _result(row):
    """Project only safe metadata. Outputs/errors may contain credentials or screenshots."""
    code = row.status
    if row.status == "completed" and row.trigger["dry_run"]:
        code = "dry_run_completed"
    elif row.status in ("skipped", "blocked"):
        outcome = (row.trigger.get("outcome") or {}).get("code")
        if outcome in ("post_unavailable", "stale_edition", "invalid_edition", "undated_edition", "admission_paused",
                       "approval_changed", "request_expired", "daily_sender_window", "reader_item_unsaved",
                       "phone_not_ready", "phone_disconnected", "profile_changed", "app_account_changed", "assignment_changed",
                       "driver_changed", "run_timeout", "reader_item_unread", "app_version_unsupported"):
            code = outcome
    elif row.status == "failed":
        err = row.error or ""
        if (row.trigger.get("screen") or {}).get("outcome") == "disconnected":
            code = "phone_disconnected"
        elif err.startswith("post '") and "' is not available:" in err:
            code = "post_unavailable"
        elif "the phone is locked" in err:
            code = "phone_locked"
        elif "Check the channel on the phone" in err:
            code = "check_channel"
        elif "channel composer is not empty" in err or "Check the draft on the phone" in err:
            code = "check_draft"
        elif err == "Backend restarted during run":
            code = "interrupted"
        else:
            code = "check_host"
    if (row.status == "completed" and row.trigger.get("remote_package") and row.kind == "linear"
            and len(row.step_results or []) == 1):
        step = row.step_results[0]
        fact = step.get("result") or {}
        if (isinstance(fact, dict) and step.get("step_type") == "reader_check_saved" and step.get("status") == "completed"
                and fact.get("after") == "saved" and fact.get("save_taps") == 0):
            code = "reader_item_saved"
        if (isinstance(fact, dict) and step.get("step_type") == "reader_check_read" and step.get("status") == "completed"
                and fact.get("after") == "read" and fact.get("mark_taps") == 0):
            code = "reader_item_read"
    edition = {}
    if row.status == "completed" and row.trigger.get("edition_check") and len(row.step_results or []) == 1:
        report = row.step_results[0].get("result") or {}
        day = report.get("source_day") if isinstance(report, dict) else None
        if (isinstance(day, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
                and report.get("state") == "current" and day == report.get("expected_day")):
            edition = {"source_day": day, "expected_day": day}
            code = "edition_current"
    proof = {}
    if row.trigger.get("required_receipts", {}).get(CHANNEL):
        effects = [effect for effect in row.trigger.get("effects", []) if effect.get("temporary_draft")]
        if (row.status == "completed" and effects and
                all(e.get("action") == "whatsapp_rehearse_draft" and e.get("state") == "confirmed" for e in effects)):
            proof = {"draft_cleared":True, "sent":False}
        elif row.status == "completed" or row.trigger.get("needs_review") and (
                effects or (row.trigger.get("outcome") or {}).get("code") == "receipt_unconfirmed"):
            code = "check_draft"
            proof = {"needs_review":True}
    return {**edition, **proof, "run_id": row.id, "template": row.trigger["template"], "status": row.status,
            "result": code, "dry_run": row.trigger["dry_run"],
            "completed_steps": row.completed_steps, "total_steps": row.total_steps,
            "started_at": row.started_at, "finished_at": row.finished_at}


def _owned(row, client, grants):
    meta = row.trigger or {}
    grant = grants.get(meta.get("template"))
    return (meta.get("type") == "remote_template" and meta.get("client_id") == client["id"]
            and grant and meta.get("approval") == grant["id"] and row.device_id == grant["device"])


def _grant_digest(client, name, grant):
    # Adding a different template to this PC does not invalidate this grant.
    reviewed = [client["id"], client["ip"], client["hash"], client.get("expires_at"), name, grant]
    return hashlib.sha256(json.dumps(reviewed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_remote(trigger, started_at, *, runtime=None, selected=None):
    """Read the host-owned approval again before the worker uses a template."""
    if time.time() > started_at + 900:
        raise BlockRun("request_expired", "The remote request expired before execution.")
    proof = trigger.get("remote_approval") or {}
    try:
        with session_scope() as session:
            locator = session.get(Setting, "template.policy." + proof["store"])
            policy = json.loads(Path(locator.value).read_text(encoding="utf-8"))
            name = trigger["template"]
            client = next(c for c in policy["clients"].values()
                          if c["id"] == trigger["client_id"] and name in c["templates"])
            grant = policy["templates"][name]
            if (not hmac.compare_digest(proof["digest"], _grant_digest(client, name, grant))
                    or not current_client(client, time.time())):
                raise ValueError()
            if "package" not in grant and (trigger["dry_run"] or trigger.get("edition_check")):
                cfg, digest = _whatsapp(session, edition=bool(trigger.get("edition_check")),
                                        revision=grant.get("binding_revision", 1))
                if grant["binding"] != digest:
                    raise ValueError()
                if trigger["dry_run"] and _daily_window(cfg):
                    raise BlockRun("daily_sender_window", "The daily sender has this time reserved.")
            if "package" in grant:
                plan = remote_packages.checked(session, runtime, grant)
                if plan.summary.get("channel_rehearsal"):
                    settings, _ = _whatsapp(session, revision=3)
                    if _daily_window(settings):
                        raise BlockRun("daily_sender_window", "The daily sender has this time reserved.")
                    _check_handlers(session, runtime, plan.root["steps"], selected)
                elif selected:
                    from devicekit.services.approval_plan import builtin
                    if selected[0] not in remote_packages.ACTIONS or not builtin(runtime, *selected):
                        raise ValueError("The approved package handler changed.")
            elif runtime is not None:
                _check_handlers(session, runtime, grant["steps"], selected)
        if "package" in grant:
            return remote_packages.verified_connection(plan, runtime, grant)
    except (OSError, ValueError, TypeError, AttributeError, LookupError, StopIteration):
        raise BlockRun("approval_changed", "Review the remote template grant and its host bindings.") from None


def _check_handlers(session, runtime, steps, selected):
    from devicekit.mixins.automation import STEP_TYPES
    approved = {step["type"] for step in steps}
    registry = runtime.step_type_registry()
    handlers = [selected] if selected is not None else [(kind, registry.get(kind)) for kind in approved]
    for kind, spec in handlers:
        if not spec or kind not in approved or registry.get(kind) is not spec:
            raise ValueError("Approved handler unavailable")
        if kind not in (CHANNEL, EDITION):
            if spec is not STEP_TYPES.get(kind):
                raise ValueError("Core handler changed")
            continue
        ext = session.get(InstalledExtension, "devicekit-whatsapp")
        expected = {"slug": ext.slug, "version": ext.version, "permissions": sorted(ext.permissions or [])}
        if (spec.get("driver") != expected or not re.fullmatch(r"[a-f0-9]{64}", ext.sha256 or "")
                or spec.get("driver_build") != ext.sha256):
            raise ValueError("Reviewed channel handler changed")


def _submit(client, grants, name, key, require_service=None, *, policy_path, runtime=None):
    run_id = str(uuid.uuid5(uuid.UUID(client["id"]), key))
    grant = grants[name]
    device = grant["device"]
    with session_scope() as s:
        admission = phone_operations.admission(s, lock=True)
        row = s.get(AutomationRun, run_id)
        if row:
            if not _owned(row, client, grants) or row.trigger["template"] != name:
                return _error("request_id_conflict", 409)
            return _response(_result(row))
        if admission["paused"]:
            return _error("admission_paused", 503)
        if require_service is not None:
            require_service()
        now = time.time()
        plan = None
        if "package" in grant:
            try:
                plan = remote_packages.checked(s, runtime, grant)
            except (ValueError, LookupError):
                return _error("approval_changed", 409)
        steps = [] if plan else deepcopy(grant["steps"])
        dry = bool(plan.summary.get("channel_rehearsal")) if plan else check_remote_steps(steps)
        edition = bool(steps and steps[0]["type"] == EDITION)
        if plan and dry:
            cfg, _ = _whatsapp(s, revision=3)
            if _daily_window(cfg):
                return _error("daily_sender_window", 429)
        elif dry or edition:
            cfg, digest = _whatsapp(s, edition=edition, revision=grant.get("binding_revision", 1))
            if grant["binding"] != digest:
                return _error("approval_changed", 503)
            if dry and _daily_window(cfg):
                return _error("daily_sender_window", 429)
            # The job carries the exact approved destination, even if settings change in queue.
            for step in steps:
                if step["type"] == CHANNEL:
                    step["config"]["channel"] = cfg["channel_name"]
        target_workflow = (grant.get("package") or {}).get("workflow") or grant["id"]
        destination = AutomationRun.automation_id == target_workflow if device is None else AutomationRun.device_id == device
        busy = s.query(AutomationRun.id).filter(
            destination,
            (AutomationRun.status.in_(["running", "queued"])) | (AutomationRun.started_at > now - 15)
        ).first()
        if busy:
            return _error("device_busy", 429)
        trigger = {"type": "remote_template", "client_id": client["id"], "approval": grant["id"],
                   "template": name, "dry_run": dry, "request_id": key}
        if dry and (plan or grant.get("binding_revision", 1) >= 3):
            trigger["required_receipts"] = {CHANNEL: {"action":"whatsapp_rehearse_draft","state":"confirmed",
                                                       "device":device,"temporary_draft":True}}
        if plan:
            trigger["remote_package"] = True
        if edition:
            trigger["edition_check"] = True
        location = str(policy_path.resolve())
        store = hashlib.sha256(location.encode()).hexdigest()
        locator = "template.policy." + store
        if not s.get(Setting, locator):
            s.add(Setting(key=locator, value=location))
        trigger["remote_approval"] = {"store": store, "digest": _grant_digest(client, name, grant)}
        if admission["generation"]:
            trigger["admission_generation"] = admission["generation"]
        root = plan.root if plan else {**grant, "steps": steps}
        from devicekit.services.run_reviews import owner_scope
        payload = workflow_dependencies.job_payload(root, plan.children if plan else {}, device, run_id, trigger)
        graph = payload.get("graph")
        row = AutomationRun(id=run_id, automation_id=root["id"], automation_name=name, budget_id=run_id,
                            owner_scope=owner_scope(root.get("workspace_id")), device_id=device, started_at=now,
                            total_steps=len(graph["nodes"] if graph else payload["steps"]),
                            kind="graph" if graph else "linear", status="queued", trigger=trigger)
        s.add(row)
        s.flush()  # The unique run id reserves the request in the SAME transaction as publication.
        from devicekit.services import run_limits
        run_limits.create(s, run_id, root)
        JobService.enqueue("automation.run_graph" if graph else "automation.run", session=s, max_attempts=1,
                           owner_type="automation_run", owner_id=row.id, payload=payload)
        return _response(_result(row), 202)


def make_app(policy_path, require_service=None, *, runtime=None):
    lock = threading.Lock()  # one listener process, serialize competing submissions

    def handle(request):
        headers = request.headers
        auth = headers.getlist("authorization")
        if (request.scope["scheme"] != "https" or not request.client or len(auth) != 1
                or not re.fullmatch("Bearer [0-9a-f]{64}", auth[0])):
            return _error("unauthorized", 401)
        if (request.scope["query_string"] or headers.get("content-length", "0") != "0"
                or "transfer-encoding" in headers or "origin" in headers):
            return _error("no_inputs_allowed", 400)
        token_hash = hashlib.sha256(auth[0][7:].encode()).hexdigest()
        try:
            # Reload the host-owned policy to honor revocation on every request.
            policy = json.loads(policy_path.read_text(encoding="utf-8"))
            client = next((c for c in policy["clients"].values()
                           if c["ip"] == request.client.host and current_client(c, time.time())
                           and hmac.compare_digest(c["hash"], token_hash)), None)
            if client is None:
                return _error("unauthorized", 401)
            grants = {name: policy["templates"][name] for name in client["templates"]}
            params = request.path_params
            if not params:
                return _response({"templates": sorted(grants)})
            if "run_id" in params:
                with session_scope() as s:
                    row = s.get(AutomationRun, str(params["run_id"]))
                    if row and _owned(row, client, grants):
                        return _response(_result(row))
                return _error("not_found", 404)
            name = params["name"]
            if name not in grants:
                return _error("not_found", 404)
            keys = headers.getlist("idempotency-key")
            if len(keys) != 1 or not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", keys[0]):
                return _error("uuid_required", 400)
            with lock:
                return _submit(client, grants, name, keys[0], require_service, policy_path=policy_path,
                               runtime=runtime)
        except Exception as exc:
            logger.error("Template API unavailable (%s)", type(exc).__name__)
            return _error("host_unavailable", 503)

    app = Starlette(routes=[
        Route("/v1/templates", handle, methods=["GET"]),
        Route("/v1/templates/{name}/runs", handle, methods=["POST"]),
        Route("/v1/runs/{run_id:uuid}", handle, methods=["GET"]),
    ])
    app.router.redirect_slashes = False
    return app
