"""Bound elapsed time and cumulative work across a workflow's entire run tree."""
from contextlib import contextmanager
from contextvars import ContextVar
import time

from devicekit.db import lock_for_edit, session_scope
from devicekit.models.automation import Automation, RunBudget
from devicekit.services.run_outcomes import BlockRun

# Name, default, minimum, maximum. Existing installations inherit these limits.
FIELDS = {
    "seconds": ("Elapsed seconds", 3600, 1, 86400),
    "attempts": ("Step attempts", 2000, 1, 100000),
    "retries": ("Retries per node", 5, 0, 20),
    "items": ("Loop items", 10000, 0, 100000),
    "branches": ("Device branches", 100, 0, 1000),
    "repairs": ("AI repair requests", 5, 0, 50),
    "repair_tokens": ("Repair model tokens", 8192, 0, 1000000),
    "repair_cents": ("Estimated repair budget (US cents)", 0, 0, 10000),
}
COUNTERS = ("attempts", "items", "branches", "repairs")
_current = ContextVar("workflow_run_budget", default=None)


def policy(values=None):
    if values is None:
        values = {}
    if not isinstance(values, dict) or values.keys() - FIELDS.keys():
        raise ValueError("Use only the listed run limits.")
    result = {}
    for name, (label, default, low, high) in FIELDS.items():
        value = values.get(name, default)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{label} must be a whole number from {low} to {high}.")
        result[name] = value
    return result


def configure(workspace, key, args=None):
    from devicekit.services.template_catalog import ReviewChanged
    with session_scope() as s:
        query = s.query(Automation).filter_by(id=key, workspace_id=workspace)
        row = (lock_for_edit(s, query) if args is not None else query).one_or_none()
        if row is None:
            raise LookupError("Unknown workflow in this workspace.")
        if args is not None:
            if not isinstance(args, dict) or set(args) != {"previous", "limits"} or not isinstance(args["limits"], dict):
                raise ValueError("Supply the reviewed limits and the new limits.")
            if args["previous"] != policy(row.execution_limits):
                raise ReviewChanged("The limits changed. Reload and review the current settings.")
            selected = policy(args["limits"])
            row.execution_limits = selected if selected != policy() else None
        return {"limits": policy(row.execution_limits),
                "fields": {k: {"label": v[0], "default": v[1], "min": v[2], "max": v[3]}
                           for k, v in FIELDS.items()}}


def create(session, run_id, automation):
    limits = policy(automation.get("execution_limits"))
    session.add(RunBudget(id=run_id, limits=limits, deadline_at=time.time() + limits["seconds"]))


def current():
    return _current.get()


@contextmanager
def using(run):
    budget = usage(run)
    if run.get("budget_id") and budget is None:
        raise BlockRun("budget_unavailable", "The initiating run's limits are unavailable.")
    token = _current.set(budget)
    try:
        yield
    finally:
        _current.reset(token)


def check_deadline():
    budget = current()
    if budget and time.time() >= budget["deadline_at"]:
        raise BlockRun("run_timeout", "The workflow reached its elapsed-time limit.")


def retry_count(requested):
    budget = current()
    return min(requested, budget["limits"]["retries"]) if budget else requested


def consume(name, count=1):
    budget = current()
    if not budget:
        return
    check_deadline()
    if not count:
        return
    column = getattr(RunBudget, name)
    maximum = budget["limits"][name]
    with session_scope() as s:
        updated = (s.query(RunBudget).filter(RunBudget.id == budget["root_id"], column <= maximum - count)
                   .update({column: column + count}, synchronize_session=False))
        if updated != 1:
            raise BlockRun("run_limit_" + name, f"This run's limit for {FIELDS[name][0].lower()} is {maximum}.")


def usage(run):
    if run.get("budget_id"):
        with session_scope() as s:
            row = s.get(RunBudget, run["budget_id"])
            if row:
                limits = policy(row.limits)
                result = {"root_id": row.id, "limits": limits, "deadline_at": row.deadline_at,
                          "used": {key: getattr(row, key) for key in COUNTERS}}
                if row.model_usage or limits["repair_cents"]:
                    from devicekit.services.repair_usage import summary
                    result["model"] = summary(row.model_usage or [])
                return result
    return None
