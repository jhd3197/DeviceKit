"""Blueprint for devicekit-whatsapp (mounted at ``/ext/devicekit-whatsapp``).

Errors use the house envelope ``{'error': msg}, status``: a bad request is 400, a driver refusal
(not installed, unsupported version, over the ceiling, not set up, wrong screen) is 409, an
unconfirmed send is 500 with ``unverified: true``, and a feed problem is 502.
"""
from flask import Blueprint, jsonify, request

import devicekit_sdk
from devicekit_sdk import appdriver

from . import adapters, daily, driver, models

SLUG = "devicekit-whatsapp"
bp = Blueprint("devicekit_whatsapp", __name__)
log = devicekit_sdk.logger(SLUG)


def _err(message, code, **extra):
    return jsonify({"error": message, **extra}), code


def _dry(data):
    value = data.get("dry_run")
    return None if value is None else driver.truthy(value)


@bp.route("/ping")
def ping():
    return jsonify({"ok": True, "extension": SLUG, "package": driver.package(),
                    "dry_run": driver.dry_run()})


@bp.route("/status", methods=["GET"])
def status():
    out = driver.status(request.args.get("device_id") or None)
    try:
        local_now, start, end = daily.window()
        out["schedule"] = {
            "daily_enabled": driver.truthy(driver.cfg().get("daily_enabled")),
            "send_at": start.isoformat(), "until": end.isoformat(), "now": local_now.isoformat(),
            "post_key": driver.post_key(),
            "recipients": len(driver.parse_recipients()),
            "post_to_channel": driver.truthy(driver.cfg().get("post_to_channel")),
        }
    except ValueError as e:
        out["schedule"] = {"problem": str(e)}
    return jsonify(out)


@bp.route("/preview", methods=["GET"])
def preview():
    """What today's send would contain, from the feed. Touches no device."""
    try:
        post = driver.pick_post(driver.fetch_feed(), request.args.get("post_key") or None)
    except (ValueError, LookupError) as e:
        return _err(str(e), 400)
    except Exception as e:  # noqa: BLE001
        return _err(f"feed error: {e}", 502)
    text = post.get("text") or ""
    return jsonify({"key": post.get("key"), "available": bool(post.get("available")),
                    "reason": post.get("reason"), "text": text, "chars": len(text)})


@bp.route("/send", methods=["POST"])
def send():
    """``{to, text?, post_key?, dry_run?, device_id?}``: one message now. Without ``text`` the
    feed's post is sent (it must be available)."""
    data = request.get_json(silent=True) or {}
    try:
        text = data.get("text") or ""
        if not text.strip():
            post = driver.pick_post(driver.fetch_feed(), data.get("post_key") or None)
            if not post.get("available") or not post.get("text"):
                return _err(f"post '{post.get('key')}' is not available: {post.get('reason')}", 409)
            text = post["text"]
        device_id = driver.resolve_device(data.get("device_id"))
        if data.get("channel"):
            return jsonify(driver.post_channel(device_id, text, channel=data["channel"], dry=_dry(data)))
        return jsonify(driver.send_direct(device_id, data.get("to"), text, dry=_dry(data)))
    except adapters.SendUnverified as e:
        return _err(str(e), 500, unverified=True)
    except appdriver.AppDriverError as e:
        return _err(str(e), 409)
    except (ValueError, LookupError) as e:
        return _err(str(e), 400)
    except Exception as e:  # noqa: BLE001 - feed / network
        return _err(str(e), 502)


@bp.route("/run-now", methods=["POST"])
def run_now():
    """Run today's daily send now, outside the time window. The ledger still applies, so a
    target that already got today's post is skipped."""
    try:
        return jsonify(daily.run(force=True))
    except (ValueError, LookupError) as e:
        return _err(str(e), 400)
    except appdriver.AppDriverError as e:
        return _err(str(e), 409)
    except Exception as e:  # noqa: BLE001
        return _err(str(e), 502)


@bp.route("/sent", methods=["GET"])
def sent():
    try:
        limit = min(int(request.args.get("limit") or 50), 500)
    except ValueError:
        limit = 50
    items = models.recent(limit)
    return jsonify({"sent": items, "count": len(items)})
