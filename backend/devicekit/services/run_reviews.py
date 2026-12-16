"""Operator observations about a run, independent of the worker's verdict."""
import time

from devicekit.db import session_scope
from devicekit.models import AutomationRun


class AlreadyReviewed(ValueError):
    pass


def owner_scope(workspace):
    return "global" if workspace is None else "workspace:" + workspace


def inbox(workspace, state, limit, offset):
    if state not in ("open", "resolved"):
        raise ValueError("Choose open or resolved reviews.")
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Use a limit between 1 and 100 and a nonnegative offset.")
    with session_scope() as s:
        query = s.query(AutomationRun).filter_by(owner_scope=owner_scope(workspace), review_state=state)
        fields = (AutomationRun.id, AutomationRun.automation_name, AutomationRun.device_id,
                  AutomationRun.finished_at, AutomationRun.review_receipt)
        rows = query.with_entities(*fields).order_by(AutomationRun.finished_at.desc(),
                                                     AutomationRun.id).offset(offset).limit(limit)
        return {"reviews": [dict(row._mapping) for row in rows], "count": query.count()}


def resolve(run_id, workspace, actor, decision, note):
    if decision not in ("observed_complete", "observed_no_effect", "closed_unconfirmed"):
        raise ValueError("Choose the observed outcome.")
    if not isinstance(note, str) or not 1 <= len(note.strip()) <= 1000:
        raise ValueError("Describe the evidence in 1 to 1000 characters.")
    observation = {"decision": decision, "note": note.strip(), "actor": actor}
    receipt = {**observation, "resolved_at": time.time()}
    with session_scope() as s:
        query = s.query(AutomationRun).filter_by(id=run_id, owner_scope=owner_scope(workspace))
        changed = query.filter_by(review_state="open").update(
            {"review_state": "resolved", "review_receipt": receipt}, synchronize_session=False)
        if changed:
            return receipt
        row = query.one_or_none()
        if not row or not row.review_state:
            raise LookupError("Unknown run review.")
        previous = row.review_receipt or {}
        if all(previous.get(key) == value for key, value in observation.items()):
            return previous
        raise AlreadyReviewed("Another observation is already recorded for this run.")
