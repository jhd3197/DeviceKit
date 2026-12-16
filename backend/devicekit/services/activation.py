"""Keep time/event/hook dispatch on a reviewed snapshot while the editor saves drafts."""
from datetime import datetime
import hashlib
import json
import uuid

from sqlalchemy.orm import object_session

from devicekit.db import lock_for_edit, session_scope
from devicekit.jobs.models import ScheduledJob
from devicekit.jobs.service import ScheduledJobService
from devicekit.models import Automation, AutomationSchedule
from devicekit.services.template_catalog import fingerprint, ReviewChanged
from devicekit.services.workflow_dependencies import collect
from devicekit.services.workflow_calendar import WorkflowCalendar
from devicekit.workflow.doc import validate_doc, TRIGGER_TYPES


def triggers(doc):
    return [n for n in (doc.get("graph") or {}).get("nodes", [])
            if n["type"] in TRIGGER_TYPES and n["type"] != "manual-trigger"]


def active(id_):
    with session_scope() as s:
        row = s.get(Automation, id_)
        return row.active_revision if row else None


def bind_manual_trigger(row):
    """Adding an interval or explicit token must never arm an unrelated graph trigger."""
    draft = row.to_dict()
    if row.active_revision:
        if revision_hash(row.active_revision) != revision_hash(_with_children(object_session(row), draft)):
            raise ReviewChanged("Activate the reviewed draft before adding another trigger.")
    elif triggers(draft):
        raise ReviewChanged("Review and activate the workflow before enabling triggers.")
    else:
        row.active_revision = _with_children(object_session(row), draft)


def _with_children(session, draft):
    def lookup(key):
        child = session.get(Automation, key)
        return child.to_dict() if child else None
    children = collect(draft, lookup)
    from devicekit.services.app_accounts import require_role
    from devicekit.services.agent_screens import validate_bindings
    for doc in (draft, *children.values()):
        require_role(doc)
        validate_bindings(doc, session)
    return {**draft, "_child_revisions": children} if children else draft


def revision_hash(doc):
    parent = fingerprint(doc)
    origin = (doc.get("template_source") or {}).get("origin")
    if not origin and not doc.get("_child_revisions"):
        return parent
    versions = [parent, doc.get("_child_revisions", {})]
    if origin:
        versions.append(origin)
    return hashlib.sha256(json.dumps(versions, sort_keys=True).encode()).hexdigest()


def _token(s, row, draft_digest):
    schedules = s.query(AutomationSchedule).filter_by(automation_id=row.id).order_by(AutomationSchedule.id)
    cron = s.query(ScheduledJob).filter_by(name=f"automation.cron.{row.id}").first()
    state = [row.id, draft_digest, row.phone_assignment, row.template_source, row.active_revision,
             row.hook_owner, row.webhook_token, (cron.enabled, cron.cron) if cron else None,
             [(a.id, a.device_id, a.interval_minutes, a.enabled) for a in schedules]]
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def review(id_, workspace):
    with session_scope() as s:
        row = s.get(Automation, id_)
        if not row or row.workspace_id != workspace:
            raise LookupError("Unknown automation")
        cron = s.query(ScheduledJob).filter_by(name=f"automation.cron.{id_}").first()
        draft = row.to_dict()
        blocker = None
        preview = None
        try:
            draft = _with_children(s, draft)
            crons = [n for n in triggers(draft) if n["type"] == "cron-trigger"]
            if crons:
                calendar = _calendar(crons)
                preview = {"calendar": calendar.config(), "occurrences": calendar.preview(datetime.utcnow())}
        except (ReviewChanged, ValueError) as exc:
            blocker = str(exc)
        digest = revision_hash(draft)
        return {"draft": draft, "active": row.active_revision, "blocker": blocker,
                "fingerprint": _token(s, row, digest), "draft_fingerprint": digest,
                "active_fingerprint": revision_hash(row.active_revision) if row.active_revision else None,
                "hook_owner": row.hook_owner, "cron": cron.to_dict() if cron else None,
                "schedule_preview": preview,
                "intervals": [a.to_dict() for a in s.query(AutomationSchedule).filter_by(automation_id=id_)]}


def _calendar(crons):
    if len(crons) != 1:
        raise ValueError("Choose one cron trigger per workflow.")
    return WorkflowCalendar.parse(crons[0].get("config") or {})


def publish(id_, workspace, expected, retire=False):
    with session_scope() as s:
        row = lock_for_edit(s, s.query(Automation).filter_by(id=id_)).one_or_none()
        if not row or row.workspace_id != workspace:
            raise LookupError("Unknown automation")
        draft = row.to_dict()
        try:
            draft = _with_children(s, draft)
        except ReviewChanged:
            if not retire:
                raise
        if expected != _token(s, row, revision_hash(draft)):
            raise ReviewChanged("Workflow changed. Review it again.")
        if not retire and draft.get("graph") is not None and not validate_doc(draft["graph"])["ok"]:
            raise ValueError("Invalid workflow")
        nodes = [] if retire else triggers(draft)
        for node in nodes:
            if node["type"] == "dk.event-trigger" and not node.get("config", {}).get("event_key"):
                raise ValueError("Select an event first.")
        crons = [n for n in nodes if n["type"] == "cron-trigger"]
        name = f"automation.cron.{id_}"
        if crons:
            cfg = crons[0].get("config") or {}
            calendar = _calendar(crons)
            next_time = calendar.next_utc(datetime.utcnow())
            sch = ScheduledJobService.ensure(
                name, "automation.trigger.cron", cron=calendar.expression, session=s,
                payload={"automation_id": id_, "device_id": cfg.get("device_id"),
                         "revision": revision_hash(draft), "calendar": calendar.config()},
                owner_type="automation", owner_id=id_)
            s.get(ScheduledJob, sch["id"]).next_run_at = next_time
        else:
            s.query(ScheduledJob).filter_by(name=name).delete()
        if any(n["type"] == "webhook-trigger" for n in nodes):
            if row.hook_owner == "manual":
                raise ValueError("Revoke the independent webhook first.")
            row.webhook_token = row.webhook_token or uuid.uuid4().hex
            row.hook_owner = "graph"
        elif retire or row.hook_owner == "graph":
            row.webhook_token = row.hook_owner = None
        if retire:
            s.query(AutomationSchedule).filter_by(automation_id=id_).update({"enabled": False})
        row.active_revision = None if retire else draft
    from devicekit.mixins.workflow import WorkflowMixin
    WorkflowMixin._event_trigger_index_cache = None
    return review(id_, workspace)
