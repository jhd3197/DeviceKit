"""Blueprint for devicekit-cleaner (mounted at ``/ext/devicekit-cleaner``).

Errors use the house envelope ``{'error': msg}, status``: 400 for a bad request, 404 for a phone
that is not connected, 409 when the cleaner refuses (the body lists each app and why) or is busy,
502 when the phone stops answering.
"""
from functools import wraps

from flask import Blueprint, current_app, jsonify, request

import devicekit_sdk
# The SDK has no scope check yet. Core's routes use this one, and a key that may only read phones
# must not be able to uninstall from here either.
from devicekit.services.scopes import require_scope

from . import cleaner, models, parse, phone

SLUG = "devicekit-cleaner"
bp = Blueprint("devicekit_cleaner", __name__)
log = devicekit_sdk.logger(SLUG)
MAX_APPS = 100


def _limit(rule):
    """Count this request against the app's own rate limiter."""
    for limiter in current_app.extensions.get("limiter", ()):
        with limiter.limit(rule):
            pass


def _errors(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except cleaner.Refused as e:
            return jsonify({"error": str(e), "refused": e.apps}), 409
        except cleaner.Busy as e:
            return jsonify({"error": str(e)}), 409
        except LookupError as e:
            return jsonify({"error": str(e)}), 404
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        except phone.PhoneError as e:
            return jsonify({"error": str(e)}), 502
    return wrapped


def _package(value):
    if not isinstance(value, str) or not parse.PACKAGE.match(value):
        raise ValueError(f"Not an app id: {value!r}")
    return value


@bp.route("/ping")
def ping():
    return jsonify({"ok": True, "extension": SLUG})


@bp.route("/devices")
@require_scope("devices:read")
@_errors
def devices():
    found = cleaner.devices()
    return jsonify({"devices": found, "count": len(found)})


@bp.route("/devices/<device_id>/scan")
@require_scope("devices:read")
@_errors
def scan(device_id):
    _limit("20 per minute")
    return jsonify(cleaner.scan(device_id))


@bp.route("/devices/<device_id>/clean", methods=["POST"])
@require_scope("devices:command")
@_errors
def clean(device_id):
    """``{"packages": [...]}``: exactly the apps the user confirmed by name."""
    _limit("5 per minute")
    data = request.get_json(silent=True)
    packages = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(packages, list) or not packages or len(packages) > MAX_APPS:
        raise ValueError(f"'packages' must list 1 to {MAX_APPS} apps")
    return jsonify(cleaner.clean(device_id, [_package(p) for p in packages]))


@bp.route("/devices/<device_id>/history")
@require_scope("devices:read")
@_errors
def history(device_id):
    rows = cleaner.history(device_id)
    return jsonify({"history": rows, "count": len(rows)})


@bp.route("/devices/<device_id>/history/<row_id>/undo", methods=["POST"])
@require_scope("devices:command")
@_errors
def undo(device_id, row_id):
    _limit("20 per minute")
    return jsonify(cleaner.undo(device_id, row_id))


def _kept():
    rows = models.kept()
    return jsonify({"keep": rows, "count": len(rows)})


@bp.route("/keep")
@require_scope("devices:read")
def kept():
    return _kept()


@bp.route("/keep", methods=["POST"])
@require_scope("devices:command")
@_errors
def add_kept():
    """``{"package", "name"?}``: never offer or remove this app, on any phone."""
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    models.add_kept(_package(data.get("package")), str(data.get("name") or "")[:200])
    return _kept()


@bp.route("/keep/<package>", methods=["DELETE"])
@require_scope("devices:command")
@_errors
def remove_kept(package):
    models.remove_kept(_package(package))
    return _kept()
