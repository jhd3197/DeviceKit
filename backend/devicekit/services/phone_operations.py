"""Single-host workflow admission and workspace-scoped screen diagnostics."""
import time

from devicekit.db import lock_for_edit, session_scope
from devicekit.models import AutomationRun
from devicekit.models.automation import ScreenReservation
from devicekit.models.setting import Setting
from devicekit.services.run_outcomes import BlockRun
from devicekit.services.run_reviews import owner_scope

KEY = "workflow.admission"
DEFAULT = {"paused": False, "revision": 0, "generation": 0}
WAIT_SECONDS = 120


def _locked_row(session):
    # Take the same lock for a pause transition, job submission and first screen claim.
    query = session.query(Setting).filter_by(key=KEY)
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
        session.execute(insert(Setting).values(key=KEY, value=DEFAULT).on_conflict_do_nothing(
            index_elements=[Setting.key]))
    row = lock_for_edit(session, query).one_or_none()
    if row is None:
        row = Setting(key=KEY, value=DEFAULT)
        session.add(row)
        session.flush()
    return row


def admission(session, *, lock=False):
    row = _locked_row(session) if lock else session.get(Setting, KEY)
    return row.value if row else DEFAULT


def check(state, generation=None):
    if state["paused"] or (generation is not None and generation != state["generation"]):
        raise BlockRun("admission_paused", "New work was paused. Start a fresh run after the host resumes.")


class ControlChanged(ValueError):
    pass


def set_paused(paused, revision, reason, actor):
    if type(paused) is not bool or type(revision) is not int or revision < 0:
        raise ValueError("Choose a pause state and supply the reviewed revision.")
    if not isinstance(reason, str) or len(reason.strip()) > 240 or (paused and not reason.strip()):
        raise ValueError("Describe the reason for pausing in up to 240 characters.")
    with session_scope() as session:
        row = _locked_row(session)
        current = row.value
        if revision != current["revision"]:
            raise ControlChanged("The host pause state changed. Refresh before updating it.")
        if current["paused"] == paused:
            return current
        now = time.time()
        row.value = {"paused": paused, "revision": revision + 1,
                     "generation": current["generation"] + int(paused),
                     "changed_at": now, "actor": actor, "reason": reason.strip()}
        row.updated_at = now
        return row.value


def snapshot(workspace, admin):
    now = time.time()
    scope = owner_scope(workspace)
    with session_scope() as session:
        state = admission(session)
        leases = session.query(ScreenReservation, AutomationRun).outerjoin(
            AutomationRun, AutomationRun.id == ScreenReservation.run_id).order_by(ScreenReservation.acquired_at)
        owners = []
        for lease, run in leases:
            if run and run.owner_scope == scope:
                owners.append({"device": lease.device_id, "run_id": run.id, "name": run.automation_name,
                               "acquired_at": lease.acquired_at})
            elif admin and workspace is None:
                owners.append({"device": lease.device_id, "acquired_at": lease.acquired_at,
                               "name": "Workflow in another workspace" if run else "Operator or SDK action"})
        query = session.query(AutomationRun).filter_by(owner_scope=scope).filter(
            AutomationRun.status.in_(("queued", "running"))).order_by(AutomationRun.started_at)
        waiting = []
        for run in query:
            trace = (run.trigger or {}).get("screen") or {}
            if trace.get("state") == "waiting":
                waiting.append({"run_id": run.id, "name": run.automation_name, "device": trace.get("device"),
                                "since": trace["waiting_since"], "deadline": trace.get("wait_deadline")})
        fields = ("paused", "revision", "changed_at", "reason", "actor") if admin else ("paused",)
        return {"admission": {key: state[key] for key in fields if key in state},
                "can_manage": admin, "owners": owners, "waiting": waiting, "observed_at": now}
