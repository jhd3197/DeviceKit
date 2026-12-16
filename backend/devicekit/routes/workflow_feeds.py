"""Workspace feed administration and the collected item inbox."""
from flask import g, jsonify, request

from devicekit.services import feed_connections as feeds, feed_digest, feed_documents, source_intake
from devicekit.services.scopes import require_scope
from devicekit.services.template_catalog import ReviewChanged


def register(bp, workspace):
    def admin():
        principal = getattr(g, "principal", None)
        return bool(getattr(principal, "is_admin", False) and getattr(principal, "kind", None) in ("user", "solo"))

    def delivery_body():
        request.max_content_length = feed_documents.MAX_BYTES
        return request.get_data(cache=False)

    @bp.get("/automations/feed-connections/<source_id>/intake")
    @require_scope("automations:read")
    def intake_status(source_id):
        try:
            return jsonify(source_intake.status(workspace(), source_id))
        except ValueError as exc:
            return jsonify(error=str(exc)), 404

    @bp.post("/automations/feed-connections/<source_id>/delivery-key")
    @require_scope("automations:write")
    def delivery_key(source_id):
        if not admin():
            return jsonify(error="A workspace administrator must manage delivery keys."), 403
        try:
            response = jsonify(source_intake.grant(workspace(), source_id, request.get_json(silent=True)))
            response.headers["Cache-Control"] = "no-store"
            return response
        except ReviewChanged:
            raise
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.post("/automations/feed-connections/<source_id>/deliver")
    @require_scope("automations:write")
    def deliver_local(source_id):
        try:
            revision = int(request.headers.get("X-Source-Revision", ""))
            return jsonify(source_intake.local(workspace(), source_id, revision, delivery_body(), request.args.get("format"))), 202
        except ReviewChanged:
            raise
        except source_intake.IntakeFull as exc:
            return jsonify(error=str(exc)), 429
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.post("/hooks/sources/<source_id>")
    def receive_webhook(source_id):
        authorization = request.headers.get("Authorization", "")
        token = authorization[7:] if authorization.startswith("Bearer ") else None
        try:
            source_intake.authorize(source_id, token)
            if request.mimetype != "application/json":
                return jsonify(error="Use application/json for this delivery."), 415
            return jsonify(source_intake.webhook(source_id, token, delivery_body())), 202
        except source_intake.DeliveryDenied as exc:
            return jsonify(error=str(exc)), 401
        except source_intake.IntakeFull as exc:
            return jsonify(error=str(exc)), 429
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.get("/automations/feed-connections")
    @require_scope("automations:read")
    def feed_connections():
        return jsonify(feeds.listing(workspace(), admin()))

    @bp.post("/automations/feed-connections")
    @require_scope("automations:write")
    def add_feed_connection():
        if not admin():
            return jsonify(error="A local administrator must bind this feed endpoint and credential."), 403
        try:
            return jsonify(feeds.create(workspace(), request.get_json(silent=True))), 201
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.put("/automations/feed-connections/<source_id>")
    @require_scope("automations:write")
    def update_feed_connection(source_id):
        if not admin():
            return jsonify(error="A local administrator must change this feed connection."), 403
        try:
            return jsonify(feeds.set_enabled(workspace(), source_id, request.get_json(silent=True)))
        except ReviewChanged:
            raise
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.get("/automations/feed-connections/<source_id>/items")
    @require_scope("automations:read")
    def feed_items(source_id):
        try:
            limit, offset = int(request.args.get("limit", 30)), int(request.args.get("offset", 0))
            return jsonify(feeds.articles(workspace(), source_id, limit, offset, request.args.get("cursor")))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @bp.get("/automations/feed-connections/<source_id>/digests")
    @require_scope("automations:read")
    def feed_digests(source_id):
        try:
            return jsonify(feed_digest.listing(workspace(), source_id))
        except ValueError as exc:
            return jsonify(error=str(exc)), 404

    @bp.get("/automations/feed-connections/<source_id>/digests/<digest_id>")
    @require_scope("automations:read")
    def read_feed_digest(source_id, digest_id):
        try:
            return jsonify(feed_digest.read(workspace(), source_id, digest_id))
        except (LookupError, ValueError) as exc:
            return jsonify(error=str(exc)), 404
