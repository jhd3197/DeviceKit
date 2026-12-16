"""Propose a separately approved workflow from a queued host action."""
from contextlib import nullcontext
from copy import deepcopy
import uuid

from devicekit.db import session_scope
from devicekit.services import approval_plan, workflow_approvals
from devicekit.services.run_outcomes import BlockRun
from devicekit.services.template_catalog import ReviewChanged

ACTION = "propose_workflow"
SOURCE_FIELD = "{{source_id}}"
DIGEST_FIELD = "{{digest_id}}"


def binding(session, client, workspace, key):
    if not isinstance(key, str) or not key or len(key) > 64 or "{{" in key:
        raise ValueError("Choose a follow-up workflow in this workspace.")
    try:
        return approval_plan.prepare(session, client, key, workspace).base_signature
    except LookupError as exc:
        raise ValueError("Choose a reviewable follow-up workflow in this workspace.") from exc


def pin(client, doc, session=None):
    nodes = (doc.get("graph") or {}).get("nodes", doc.get("steps") or [])
    if not any(node.get("type") in (ACTION, "dk."+ACTION) for node in nodes):
        return doc
    pinned = deepcopy(doc)
    nodes = (pinned.get("graph") or {}).get("nodes", pinned.get("steps") or [])
    with (nullcontext(session) if session is not None else session_scope()) as s:
        for node in nodes:
            if node.get("type") not in (ACTION, "dk."+ACTION):
                continue
            config = node.setdefault("config", {})
            signature = binding(s, client, pinned.get("workspace_id"), config.get("workflow_id"))
            if config.get("target_revision", signature) != signature:
                raise ReviewChanged("Review the installed follow-up binding. Its workflow or assigned phone changed.")
            config["target_revision"] = signature
    return pinned


def propose(client, config, device):
    from devicekit.services.workflow_screen import proposal_parent
    parent = proposal_parent()
    scope = parent.get("owner_scope")
    if not scope or (scope != "global" and not scope.startswith("workspace:")):
        raise BlockRun("workflow_required", "The requesting workflow has no workspace identity.")
    workspace = None if scope == "global" else scope.removeprefix("workspace:")
    mode = config.get("context_mode", "none")
    if mode not in ("none", "digest") or not config.get("target_revision"):
        raise BlockRun("approval_target_changed", "Review the saved follow-up binding.")
    target = config["workflow_id"]
    item = None
    if mode == "digest":
        item = {"source_id": config.get("item_source"), "digest_id": config.get("item_digest")}
        if not all(isinstance(v, str) and v for v in item.values()):
            raise BlockRun("approval_item_missing", "This proposal needs a saved digest from the preceding step.")
    basis = [scope, target, config["target_revision"], item or parent["id"]]
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, "devicekit/proposal/" + approval_plan.digest(basis)))
    try:
        row = workflow_approvals.create(client, workspace, target, "workflow:"+parent["automation_id"],
                                        {"request_id": key, "item": item}, target_signature=config["target_revision"],
                                        parent_run=parent["id"])
    except (LookupError, ValueError, OSError) as exc:
        raise BlockRun("approval_target_changed", str(exc)) from None
    return {"request_id": row["id"], "state": row["state"]}


def rehearse(client, config, device):
    return {"would_request_approval": True, "requires_saved_digest": config.get("context_mode") == "digest"}
