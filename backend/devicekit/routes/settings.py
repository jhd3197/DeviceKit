"""Durable app-settings routes (plan 12).

``GET /settings`` returns the full settings object (every declared key, with secret values
redacted to booleans); ``PUT /settings`` merges a flat ``{key: value}`` map and returns the
refreshed object. The pre-existing in-memory ``/config`` blueprint is left untouched for
backward compatibility; ``/settings`` is the durable, schema-backed store.
"""
from flask import Blueprint, g, jsonify, request


def make_blueprint(client, limiter):
    bp = Blueprint('settings', __name__)

    @bp.route('/settings/template-access', methods=['GET', 'POST'])
    def template_access():
        """Inspect remote template grants or restrict an existing client's access."""
        import template_policy
        principal = getattr(g, 'principal', None)
        if (not getattr(principal, 'is_admin', False) or
                getattr(principal, 'kind', '') not in ('user', 'solo', 'legacy')):
            return jsonify(error="A host administrator is required."), 403
        try:
            if request.method == 'GET':
                result = template_policy.inspect()
            else:
                data = request.get_json(silent=True)
                if not isinstance(data, dict):
                    return jsonify(error="Expected a reviewed access change."), 400
                result = template_policy.restrict(data, getattr(principal, 'username', None) or principal.kind)
        except template_policy.PolicyChanged as exc:
            return jsonify(error=str(exc)), 409
        except LookupError:
            return jsonify(error="Unknown client or invalid host policy."), 404
        except (FileNotFoundError, PermissionError):
            return jsonify(error="The local template policy is unavailable."), 409
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        response = jsonify(result)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @bp.route('/settings')
    def settings_get():
        return jsonify({'settings': client.get_all_settings()})

    @bp.route('/settings', methods=['PUT'])
    def settings_update():
        data = request.get_json(silent=True) or {}
        try:
            settings = client.update_settings(data)
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
        return jsonify({'settings': settings})

    return bp
