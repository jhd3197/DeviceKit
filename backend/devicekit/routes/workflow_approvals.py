"""Request a reviewed run and resolve the decision from a local operator session."""
from flask import g, jsonify, request

from devicekit.services import workflow_approvals as approvals
from devicekit.services.scopes import require_scope
from devicekit.services.template_catalog import ReviewChanged


def _operator():
    principal = getattr(g, "principal", None)
    if getattr(principal, "kind", None) == "solo":
        return True
    if getattr(principal, "kind", None) == "user":
        return bool(getattr(principal, "is_admin", False) or principal.can("automations", "write"))
    return False


def _actor():
    principal = g.principal
    return (getattr(principal, "user_id", None) or getattr(principal, "api_key_id", None)
            or getattr(principal, "kind", "local"))


def register(bp, client, workspace):
    @bp.post("/automations/runs/<run_id>/selector-repair")
    @require_scope("automations:write")
    def review_selector(run_id):
        if not _operator():
            return jsonify(error="Open this run in a local operator session to review the draft."), 403
        from devicekit.services import selector_repairs
        try:
            return jsonify(selector_repairs.review(client, workspace(), run_id, _actor(), request.get_json(silent=True)))
        except ReviewChanged:
            raise
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.post("/automations/<automation_id>/approval-requests")
    @require_scope("automations:run")
    def request_workflow_approval(automation_id):
        try:
            return jsonify(approvals.create(client, workspace(), automation_id, _actor(), request.get_json(silent=True))), 201
        except ReviewChanged:
            raise
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except (ValueError, OSError) as exc:
            return jsonify(error=str(exc)), 400

    @bp.get("/automations/approval-requests")
    @require_scope("automations:read")
    def approval_requests():
        try:
            result = approvals.listing(workspace(), request.args.get("state", "pending"), int(request.args.get("offset", 0)))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify({**result, "can_decide": _operator()})

    @bp.get("/automations/approval-requests/<key>")
    @require_scope("automations:read")
    def read_approval_request(key):
        try:
            return jsonify({**approvals.read(workspace(), key), "can_decide": _operator()})
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    @bp.post("/automations/approval-requests/<key>/decision")
    @require_scope("automations:run")
    def resolve_approval_request(key):
        if not _operator():
            return jsonify(error="A local operator with workflow write access must decide this request."), 403
        try:
            result, status = approvals.decide(client, workspace(), key, _actor(), request.get_json(silent=True))
            return jsonify({**result, **({"error": "This request is " + result["state"] + "."} if status == 409 else {})}), status
        except ReviewChanged:
            raise
        except LookupError as exc:
            return jsonify(error=str(exc)), 404
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
