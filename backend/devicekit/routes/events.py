"""Server-Sent Events (SSE) stream route.

The broadcast infrastructure and client registry live on ``EventsMixin``
(``client.broadcast`` / ``client.sse_stream``); this blueprint only exposes the HTTP
endpoint.
"""
from flask import Blueprint, Response, g, request
from devicekit.services.gate import authorize


def make_blueprint(client, limiter):
    bp = Blueprint('events', __name__)

    @bp.route('/events/stream')
    def sse_stream():
        original = request._get_current_object()
        def refresh():
            principal, error = authorize(client, original)
            return principal if not error else None
        return Response(
            client.sse_stream(g.principal, refresh=refresh),
            mimetype='text/event-stream',
            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
        )

    return bp
