"""Durable operator decisions. Pending proposals own neither a worker nor a screen."""
from dataclasses import dataclass
import time
import uuid

from sqlalchemy import or_

from devicekit.db import session_scope
from devicekit.models.automation import WorkflowApproval
from devicekit.services import approval_plan, phone_operations
from devicekit.services.run_reviews import owner_scope
from devicekit.services.template_catalog import ReviewChanged


def _view(row):
    state = "expired" if row.state == "pending" and row.expires_at <= time.time() else row.state
    return {"id": row.id, "workflow_id": row.workflow_id, "state": state, "fingerprint": row.fingerprint,
            "summary": row.proposal["summary"], "phone": row.proposal["phone"], "requested_by": row.requested_by,
            "created_at": row.created_at, "expires_at": row.expires_at, "decided_by": row.decided_by,
            "decided_at": row.decided_at, "run_id": row.run_id, "parent_run": row.proposal.get("parent_run")}


def _row(session, workspace, key, *, lock=False):
    query = session.query(WorkflowApproval).filter_by(id=key, owner_scope=owner_scope(workspace))
    row = (query.with_for_update() if lock else query).one_or_none()
    if not row:
        raise LookupError("Unknown approval request in this workspace.")
    return row


def listing(workspace, status="pending", offset=0):
    if status not in ("pending", "history") or not 0 <= offset <= 100000:
        raise ValueError("Choose pending requests or decision history and a nonnegative offset.")
    now = time.time()
    with session_scope() as s:
        query = s.query(WorkflowApproval).filter_by(owner_scope=owner_scope(workspace))
        query = (query.filter(WorkflowApproval.state == "pending", WorkflowApproval.expires_at > now)
                 if status == "pending" else query.filter(or_(WorkflowApproval.state != "pending", WorkflowApproval.expires_at <= now)))
        rows = query.order_by(WorkflowApproval.created_at.desc(), WorkflowApproval.id).offset(offset).limit(25)
        return {"count": query.count(), "items": [_view(row) for row in rows]}


def read(workspace, key):
    with session_scope() as s:
        return _view(_row(s, workspace, key))


def _repeat(row, workspace, workflow_id, actor, args, parent_run):
    shared_item = bool(parent_run and row.proposal.get("parent_run") and args["item"])
    if (row.owner_scope != owner_scope(workspace) or row.workflow_id != workflow_id or (row.requested_by != actor and not shared_item)
            or row.proposal["args"] != args):
        raise ReviewChanged("This request ID has already been used for another proposal.")
    return _view(row)


def create(client, workspace, workflow_id, actor, data, *, target_signature=None, parent_run=None):
    if not isinstance(data, dict) or data.keys() - {"request_id", "expires_minutes", "item"}:
        raise ValueError("Supply a request UUID and an optional expiry or saved digest.")
    try:
        key = str(uuid.UUID(str(data.get("request_id"))))
    except ValueError:
        raise ValueError("Supply a request UUID so a retry reuses the same proposal.") from None
    minutes = data.get("expires_minutes", 15)
    if type(minutes) is not int or not 1 <= minutes <= 60:
        raise ValueError("Approval requests expire after 1 to 60 minutes.")
    args = {"expires_minutes": minutes, "item": data.get("item")}
    with session_scope() as s:
        existing = s.get(WorkflowApproval, key)
        if existing:
            return _repeat(existing, workspace, workflow_id, actor, args, parent_run)
        plan = approval_plan.prepare(s, client, workflow_id, workspace, args["item"])
        if target_signature is not None and target_signature != plan.base_signature:
            raise ReviewChanged("Review the changed follow-up workflow before proposing its next run.")
    phone = plan.hardware(client)
    with session_scope() as s:
        admission = phone_operations.admission(s, lock=True)
        existing = s.get(WorkflowApproval, key)
        if existing:
            return _repeat(existing, workspace, workflow_id, actor, args, parent_run)
        if admission["paused"]:
            raise ReviewChanged("New work is paused on this host.")
        now = time.time()
        pending = s.query(WorkflowApproval.id).filter_by(owner_scope=owner_scope(workspace), state="pending")
        if pending.filter(WorkflowApproval.expires_at > now).limit(100).count() >= 100:
            raise ReviewChanged("Resolve a pending request before adding another.")
        if approval_plan.prepare(s, client, workflow_id, workspace, args["item"]).signature != plan.signature:
            raise ReviewChanged("The workflow changed while checking its target.")
        expires = now + minutes*60
        proposal = {"summary": plan.summary, "phone": phone, "signature": plan.signature,
                    "generation": admission["generation"], "args": args, "parent_run": parent_run}
        row = WorkflowApproval(id=key, owner_scope=owner_scope(workspace), workflow_id=workflow_id,
                               state="pending", fingerprint=approval_plan.digest([key, expires, proposal]),
                               proposal=proposal, requested_by=actor, created_at=now, expires_at=expires)
        s.add(row)
        return _view(row)


def _decided(row, state, actor):
    row.state, row.decided_by, row.decided_at = state, actor, time.time()


def _current(session, client, workspace, row):
    plan = approval_plan.prepare(session, client, row.workflow_id, workspace, row.proposal["args"]["item"],
                                 checkpoint=row.proposal.get("checkpoint"))
    if plan.signature != row.proposal["signature"]:
        raise ReviewChanged("The workflow, its item or its action revision changed.")
    return plan


@dataclass
class Claim:
    workspace: str | None
    request_id: str
    actor: str
    fingerprint: str

    def reserve(self, session, client, run_id, admission):
        """Commit the decision with the run, job and delivery pointer in the caller's transaction."""
        row = _row(session, self.workspace, self.request_id, lock=True)
        if row.fingerprint != self.fingerprint:
            raise ReviewChanged("Reload the approval request before deciding.")
        if row.state != "pending":
            return False
        if row.expires_at <= time.time():
            _decided(row, "expired", self.actor)
            return False
        try:
            if admission["paused"] or admission["generation"] != row.proposal["generation"]:
                raise ReviewChanged("Host admission changed.")
            _current(session, client, self.workspace, row)
        except (ValueError, LookupError):
            _decided(row, "changed", self.actor)
            return False
        _decided(row, "approved", self.actor)
        row.run_id = run_id
        return True


def _close(workspace, key, actor, expected, state):
    with session_scope() as s:
        phone_operations.admission(s, lock=True)
        row = _row(s, workspace, key, lock=True)
        if row.fingerprint != expected:
            raise ReviewChanged("Reload the approval request before deciding.")
        if row.state == "pending":
            _decided(row, "expired" if row.expires_at <= time.time() else state, actor)
        return _view(row)


def decide(client, workspace, key, actor, data):
    if not isinstance(data, dict) or set(data) != {"decision", "fingerprint"} or data["decision"] not in ("approve", "decline"):
        raise ValueError("Choose approve or decline and provide the reviewed fingerprint.")
    expected = data["fingerprint"]
    view = read(workspace, key)
    if view["fingerprint"] != expected:
        raise ReviewChanged("Reload the approval request before deciding.")
    if "completed_before_approval" in view["summary"]:
        from devicekit.services import workflow_checkpoints
        return workflow_checkpoints.decide(client, workspace, key, actor, data)
    outcome = "approved" if data["decision"] == "approve" else "declined"
    if view["state"] == "pending" and outcome == "approved":
        try:
            with session_scope() as s:
                row = _row(s, workspace, key)
                plan = _current(s, client, workspace, row)
                phone = row.proposal["phone"]
            if plan.hardware(client) != phone:
                raise ReviewChanged("The reviewed phone, Android profile or app version changed.")
        except (LookupError, ValueError, OSError):
            view = _close(workspace, key, actor, expected, "changed")
        else:
            claim = Claim(workspace, key, actor, expected)
            item = plan.summary["item"]
            trigger = {"digest": {key: item[key] for key in ("source_id", "digest_id")}} if item else None
            client._queue_snapshot(plan.root, plan.device, "operator_approval", trigger, False, plan.children, [],
                                   approval=claim)
            view = read(workspace, key)
    elif view["state"] in ("expired", "pending"):
        view = _close(workspace, key, actor, expected, outcome)
    return view, 200 if view["state"] == outcome else 409


def verify(client, record, selected=None):
    key = record["trigger"]["approval"]["id"]
    scope = record.get("owner_scope")
    workspace = None if scope == "global" else (scope or "").removeprefix("workspace:")
    with session_scope() as s:
        row = _row(s, workspace, key)
        if (row.state != "approved" or row.run_id != record["id"] or row.expires_at <= time.time()
                or row.fingerprint != record["trigger"]["approval"]["fingerprint"]):
            raise ReviewChanged("The operator approval is unavailable or expired.")
        admission = phone_operations.admission(s)
        if admission["paused"] or admission["generation"] != row.proposal["generation"]:
            raise ReviewChanged("The host was paused after approval.")
        plan = _current(s, client, workspace, row)
        phone = row.proposal["phone"]
    if selected and not approval_plan.builtin(client, *selected):
        raise ReviewChanged("The registered action changed after approval.")
    if plan.hardware(client) != phone:
        raise ReviewChanged("The reviewed phone, Android profile or app version changed.")
