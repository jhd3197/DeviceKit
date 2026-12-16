"""Pause a linear run at an operator decision and resume the same run exactly once."""
import json
import time
import uuid

from devicekit.db import session_scope
from devicekit.jobs.service import JobService
from devicekit.models import AutomationRun
from devicekit.models.automation import RunBudget, WorkflowApproval
from devicekit.services import approval_plan, phone_operations, workflow_approvals, workflow_screen
from devicekit.services.run_outcomes import BlockRun, CancelRun
from devicekit.services.template_catalog import ReviewChanged, fingerprint

ACTION = "wait_for_approval"
WAITING = "awaiting_approval"


def positions(doc):
    graph = doc.get("graph")
    steps = (graph or {}).get("nodes", doc.get("steps") or [])
    indexes = [i for i, step in enumerate(steps) if step.get("type") in (ACTION, "dk." + ACTION)]
    if not indexes:
        return []
    if graph:
        from devicekit.services import graph_checkpoints
        steps, index = graph_checkpoints.inspect(graph)
        indexes = [index]
    elif any(steps[index].get("type") != ACTION for index in indexes):
        raise ValueError("Use the step-list approval action in a step-list workflow.")
    for index in indexes:
        if index + 1 == len(steps) or index + 1 in indexes:
            raise ValueError("Place at least one action after each operator approval.")
        step = steps[index]
        if step.get("disabled") or (step.get("retry") or {}).get("count", 0):
            raise ValueError("Remove retries and enable each operator approval.")
        config = step.get("config") or {}
        minutes = config.get("expires_minutes", 15)
        if set(config) - {"expires_minutes"} or type(minutes) is not int or not 1 <= minutes <= 60:
            raise ValueError("Set the approval expiry to a whole number from 1 to 60 minutes.")
    if any("{{" in json.dumps(step.get("config") or {}) for step in steps[indexes[0]+1:]):
        raise ValueError("Use literal inputs for the actions the operator will review.")
    return indexes


def is_builtin(client, kind, selected):
    from devicekit.mixins.automation import STEP_TYPES
    return kind == ACTION and selected is STEP_TYPES[ACTION] and ACTION not in getattr(client, "_ext_step_types", {})


def validate_queue(client, doc, children, device, trigger):
    if any(positions(child) for child in children.values()):
        raise ValueError("Run the workflow with an approval step directly.")
    indexes = positions(doc)
    if not indexes:
        return
    if not is_builtin(client, ACTION, client.step_type_registry().get(ACTION)):
        raise ValueError("The registered approval step changed.")
    signatures = {}
    with session_scope() as s:
        for index in indexes:
            plan = approval_plan.prepare(s, client, doc["id"], doc.get("workspace_id"), checkpoint=index)
            if (fingerprint(doc) != fingerprint(plan.root) or plan.device != device
                    or any(plan.root.get(k) != doc.get(k) for k in ("execution_limits", "phone_assignment", "template_source"))):
                raise ReviewChanged("Review the current workflow and its assigned phone before starting this approval step.")
            signatures[str(index)] = plan.signature
    trigger["checkpoint_plan"] = signatures[str(indexes[0])] if len(indexes) == 1 else signatures


def direct(client, config, device):
    raise BlockRun("workflow_required", "Run this approval step in its saved step-list workflow.")


def rehearse(client, config, device):
    return "The live run will release the phone and wait for an operator."


def _key(run_id, index):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"devicekit/checkpoint/{run_id}/{index}"))


def continuation_job(key):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "devicekit/continue/" + key))


def suspend(client, record, index, result, minutes, *, graph_state=None, prefix_records=None):
    workflow_screen.proposal_parent()  # Release and persist the current screen receipt before suspending.
    scope = record["owner_scope"]
    workspace = None if scope == "global" else scope.removeprefix("workspace:")
    key = _key(record["id"], index)
    trigger = record["trigger"]
    try:
        with session_scope() as s:
            plan = approval_plan.prepare(s, client, record["automation_id"], workspace, checkpoint=index)
        queued = trigger.get("checkpoint_plan")
        expected = queued.get(str(index)) if isinstance(queued, dict) else queued
        if plan.signature != expected:
            raise ReviewChanged("The reviewed workflow or its binding changed before the approval step.")
        phone = plan.hardware(client)
        with session_scope() as s:
            admission = phone_operations.admission(s, lock=True)
            phone_operations.check(admission, trigger.get("admission_generation", 0))
            run = s.query(AutomationRun).filter_by(id=record["id"]).with_for_update().one()
            if run.cancel_requested_at or run.status != "running":
                raise CancelRun()
            if approval_plan.prepare(s, client, run.automation_id, workspace, checkpoint=index).signature != plan.signature:
                raise ReviewChanged("The workflow changed while checking its phone.")
            now = time.time()
            budget = s.get(RunBudget, run.budget_id)
            expires = min(now + minutes*60, budget.deadline_at)
            if now >= expires:
                raise BlockRun("run_timeout", "The workflow reached its elapsed-time limit.")
            proposal = {"summary": plan.summary, "phone": phone, "signature": plan.signature,
                        "generation": admission["generation"], "args": {"item": None},
                        "checkpoint": index, "parent_run": run.id}
            if graph_state is not None:
                proposal["graph_state"] = graph_state
                proposal["summary"] = {**plan.summary, "completed_before_approval":
                                       sum(r["status"] == "completed" for r in prefix_records)}
            s.add(WorkflowApproval(id=key, owner_scope=scope, workflow_id=run.automation_id,
                  run_id=run.id, requested_by="workflow:" + run.automation_id, state="pending", proposal=proposal,
                  fingerprint=approval_plan.digest([key, expires, proposal]), created_at=now, expires_at=expires))
            run.status = WAITING
            run.current_step_index = index
            prefix = (run.step_results or []) if prefix_records is None else prefix_records
            run.step_results = [*prefix, {**result, "status": WAITING, "approval_id": key}]
            run.completed_steps = sum(step["status"] == "completed" for step in prefix)
            run.trigger = {**trigger, "checkpoint_id": key}
    except (ValueError, LookupError, OSError) as exc:
        raise BlockRun("approval_changed", str(exc)) from None


def _finish(run, row, state, actor):
    workflow_approvals._decided(row, state, actor)
    message = {"declined": "The operator declined the remaining actions.", "expired": "The approval deadline passed.",
               "cancelled": "The operator cancelled this run.", "changed": "The reviewed workflow or its phone changed."}[state]
    run.status = "cancelled" if state in ("declined", "cancelled") else "blocked"
    run.finished_at = time.time()
    run.trigger = {**run.trigger, "outcome": {"code": "approval_"+state, "message": message}}
    run.step_results = [*run.step_results[:-1], {**run.step_results[-1], "status": state, "output": message}]


def decide(client, workspace, key, actor, data):
    expected = data["fingerprint"]
    desired = "approved" if data["decision"] == "approve" else "declined"
    state = desired
    if state == "approved":
        try:
            with session_scope() as s:
                row = workflow_approvals._row(s, workspace, key)
                if row.state == "pending" and row.expires_at > time.time():
                    plan = workflow_approvals._current(s, client, workspace, row)
                    if plan.hardware(client) != row.proposal["phone"]:
                        state = "changed"
        except (ValueError, LookupError, OSError):
            state = "changed"
    with session_scope() as s:
        admission = phone_operations.admission(s, lock=True)
        row = workflow_approvals._row(s, workspace, key, lock=True)
        if row.fingerprint != expected:
            raise ReviewChanged("Reload the approval request before deciding.")
        if row.state == "pending":
            run = s.query(AutomationRun).filter_by(id=row.run_id).with_for_update().one()
            if run.status != WAITING or run.trigger.get("checkpoint_id") != key:
                raise ReviewChanged("The run is no longer waiting at this approval step.")
            if row.expires_at <= time.time():
                state = "expired"
            if state == "approved":
                try:
                    if admission["paused"] or admission["generation"] != row.proposal["generation"]:
                        raise ReviewChanged("Host admission changed.")
                    plan = workflow_approvals._current(s, client, workspace, row)
                except (ValueError, LookupError):
                    state = "changed"
            if state == "approved":
                index = row.proposal["checkpoint"]
                workflow_approvals._decided(row, state, actor)
                run.trigger = {**run.trigger, "resume_approval": key, "approval": {"id": key, "fingerprint": expected}}
                run.step_results = [*run.step_results[:-1], {**run.step_results[-1], "status": "completed",
                                    "output": "Approved by " + actor}]
                run.completed_steps = sum(step["status"] == "completed" for step in run.step_results)
                run.status = "queued"
                payload = {"run_id": run.id, "automation_id": run.automation_id, "device_id": plan.device,
                           "continuation":key, "self_heal":False}
                if "graph_state" in row.proposal:
                    payload.update(graph=plan.root["graph"], children=plan.children, trigger=run.trigger)
                    kind = "automation.run_graph"
                else:
                    payload["steps"] = plan.root["steps"]
                    kind = "automation.run"
                JobService.enqueue(kind, job_id=continuation_job(key), max_attempts=1, session=s,
                                   owner_type="automation_run", owner_id=run.id, payload=payload)
            else:
                _finish(run, row, state, actor)
        view = workflow_approvals._view(row)
        return view, 200 if view["state"] == desired else 409


def cancel(run_id):
    with session_scope() as s:
        if not s.query(AutomationRun.id).filter_by(id=run_id, status=WAITING).first():
            return False
    with session_scope() as s:
        phone_operations.admission(s, lock=True)
        run = s.query(AutomationRun).filter_by(id=run_id, status=WAITING).with_for_update().one_or_none()
        if not run:
            return False
        row = s.get(WorkflowApproval, run.trigger["checkpoint_id"])
        run.cancel_requested_at = time.time()
        _finish(run, row, "cancelled", "operator")
        return True


def expire_waiting():
    with session_scope() as s:
        due = s.query(WorkflowApproval.id).filter(WorkflowApproval.state == "pending",
              WorkflowApproval.expires_at <= time.time(), WorkflowApproval.run_id.isnot(None)).limit(200).all()
    if due:
        with session_scope() as s:
            phone_operations.admission(s, lock=True)
            for (key,) in due:
                row = s.query(WorkflowApproval).filter_by(id=key, state="pending").with_for_update().one_or_none()
                if row and "checkpoint" in row.proposal:
                    run = s.query(AutomationRun).filter_by(id=row.run_id, status=WAITING).with_for_update().one_or_none()
                    if run:
                        _finish(run, row, "expired", "host")
