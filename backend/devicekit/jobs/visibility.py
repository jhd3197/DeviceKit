"""Record which workspace owns a job when it is published. Historical jobs keep that owner."""
from devicekit.services.run_reviews import owner_scope

HOST = "host"
UNKNOWN = "unresolved"


def scope_at_submission(session, owner_type, owner_id, *, scheduled_job_id=None, payload=None):
    from devicekit.jobs.models import ScheduledJob
    from devicekit.models.automation import Automation, AutomationRun
    if owner_type == "schedule":
        row = (session.get(ScheduledJob, scheduled_job_id) if scheduled_job_id is not None else
               session.query(ScheduledJob).filter_by(name=owner_id).one_or_none())
        return (row.visibility_scope if row else None) or UNKNOWN
    if owner_type == "automation":
        row = session.get(Automation, owner_id) if owner_id else None
        return owner_scope(row.workspace_id) if row else UNKNOWN
    if owner_type == "notification":
        from devicekit.models.notification import Notification
        row = session.get(Notification, owner_id) if owner_id else None
        if row and row.subject_type == "automation_run":
            return "global" if row.recipient == "default" else row.recipient
    if owner_type == "event_trigger" and str(owner_id).startswith("automation.run."):
        data = (payload or {}).get("data") or {}
        owner_type, owner_id = "automation_run", data.get("run_id") if isinstance(data, dict) else None
    if owner_type == "automation_run":
        row = session.get(AutomationRun, owner_id) if owner_id else None
        return (row.owner_scope if row else None) or UNKNOWN
    return HOST


def allowed_scopes(principal, action):
    if not principal or not hasattr(principal, "can"):
        return ()
    workspace = principal.workspace_id
    machine = getattr(principal, "scopes", None) is not None
    workflow_verb = action if machine or action != "run" else "write"
    scopes = []
    if principal.is_admin or principal.can("automations", workflow_verb):
        scopes.append(owner_scope(workspace))
    if workspace is None and (principal.is_admin or principal.can("settings", "read" if action == "read" else "write")):
        scopes.append(HOST)
    return tuple(scopes)


def restrict(query, model, scopes):
    return query if scopes is None else query.filter(model.visibility_scope.in_(scopes))
