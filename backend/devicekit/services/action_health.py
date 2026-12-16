"""Workspace action outcomes used to compare app and shared action versions."""
from collections import Counter
from contextlib import contextmanager
import time

from devicekit.db import session_scope
from devicekit.models.automation import ActionObservation, AutomationRun
from devicekit.services.run_reviews import owner_scope
from devicekit.services.run_outcomes import TERMINAL

WINDOW_DAYS = 30
MAX_ATTEMPTS = 2000


@contextmanager
def observation(owner, device, action, revision, package, check_id=None, name="Save Reader item"):
    evidence = {}
    if owner is None or not owner.held or not owner.record.get("owner_scope"):
        yield evidence
        return
    with session_scope() as session:
        row = ActionObservation(run_id=owner.record["id"], owner_scope=owner.record["owner_scope"],
                                device=device, identity=owner.held, action=action, revision=revision, action_name=name,
                                package=package, check_id=check_id, observed_at=time.time(), state="started",
                                mode="rehearsal" if owner.record["trigger"].get("rehearsal") else "live")
        session.add(row)
        session.flush()
        key = row.id
    try:
        yield evidence
    except Exception:
        uncertain = bool(owner.record["trigger"].get("needs_review"))
        _finish(key, evidence, "unconfirmed" if uncertain else "failed")
        raise
    else:
        _finish(key, evidence, "verified")


def _finish(key, evidence, state):
    with session_scope() as session:
        row = session.get(ActionObservation, key)
        if row:
            row.version_code = evidence.get("version_code")
            row.state = state
            row.reason = evidence.get("reason") if state != "verified" else None


def report(workspace, mode):
    if mode not in ("live", "rehearsal"):
        raise ValueError("Choose live or rehearsal results.")
    since = time.time() - WINDOW_DAYS * 86400
    with session_scope() as session:
        rows = (session.query(ActionObservation, AutomationRun.status)
                .join(AutomationRun, ActionObservation.run_id == AutomationRun.id)
                .filter(ActionObservation.owner_scope == owner_scope(workspace), ActionObservation.mode == mode,
                        ActionObservation.observed_at >= since)
                .order_by(ActionObservation.observed_at.desc(), ActionObservation.id.desc())
                .limit(MAX_ATTEMPTS + 1).all())
        groups = {}
        for row, run_status in rows[:MAX_ATTEMPTS]:
            key = (row.action, row.check_id, row.identity, row.package, row.version_code, row.revision)
            if key not in groups:
                groups[key] = {"id": row.id, "action": row.action, "check_id": row.check_id,
                               "name": row.action_name,
                               "device": row.device, "package": row.package, "version_code": row.version_code,
                               "revision": row.revision, "counts": Counter(), "reasons": Counter(),
                               "last_at": row.observed_at, "last_run_id": row.run_id, "last_failure_run_id": None}
            group = groups[key]
            state = row.state
            if state == "started" and run_status in TERMINAL:
                state = "unconfirmed"
            group["counts"][state] += 1
            if state in ("failed", "unconfirmed"):
                group["last_failure_run_id"] = group["last_failure_run_id"] or row.run_id
                group["reasons"][row.reason or ("Outcome unconfirmed" if state == "unconfirmed" else "Verification failed")] += 1
        ordered = sorted(groups.values(), key=lambda g: (bool(g["last_failure_run_id"]), g["last_at"]), reverse=True)
        return {"mode": mode, "days": WINDOW_DAYS, "limit": MAX_ATTEMPTS, "truncated": len(rows) > MAX_ATTEMPTS,
                "observations": min(len(rows), MAX_ATTEMPTS), "groups": ordered}


def trial_evidence(session, workspace, action, trial):
    """Only outcomes for this revision on the trial hardware count towards its review."""
    query = (session.query(ActionObservation, AutomationRun.status)
             .join(AutomationRun, ActionObservation.run_id == AutomationRun.id)
             .filter(ActionObservation.owner_scope == owner_scope(workspace),
                     ActionObservation.identity == trial["identity"], ActionObservation.revision == trial["version"]))
    if action.kind == "check":
        query = query.filter(ActionObservation.check_id == action.id, ActionObservation.action == "screen_check")
    else:
        query = query.filter(ActionObservation.action.in_(("reader_ensure_saved","reader_check_saved")), ActionObservation.check_id.is_(None))
    if trial.get("started_at"):
        query = query.filter(ActionObservation.observed_at >= trial["started_at"])
    rows = query.order_by(ActionObservation.observed_at.desc(), ActionObservation.id.desc()).limit(201).all()
    modes = {}
    for row, status in rows[:200]:
        counts = modes.setdefault(row.mode, {"states":Counter(), "latest_run":row.run_id, "latest_failure":None})
        state = "unconfirmed" if row.state == "started" and status in TERMINAL else row.state
        counts["states"][state] += 1
        if state in ("failed","unconfirmed") and not counts["latest_failure"]:
            counts["latest_failure"] = row.run_id
    return {"modes":modes, "truncated":len(rows) > 200, "started_at":trial.get("started_at")}
