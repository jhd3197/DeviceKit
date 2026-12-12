"""Automation step types for devicekit-whatsapp. The AutomationEditor renders each step's config
form from this registry. Every step delegates to :mod:`driver`, so an unsupported version, a
missing adapter or an over-ceiling device raises and fails the step loud rather than tapping.

Each send step has a ``dry_run`` choice: ``config`` (follow the extension's dry_run setting),
``yes`` or ``no``.
"""
from . import driver

SLUG = "devicekit-whatsapp"


def _dry(config):
    choice = str(config.get("dry_run") or "config").strip().lower()
    return None if choice == "config" else choice in ("yes", "true", "1", "on")


def _text(config):
    if (config.get("text") or "").strip():
        return config["text"]
    post = driver.pick_post(driver.fetch_feed(), config.get("post_key") or None)
    if not post.get("available") or not post.get("text"):
        raise Exception(f"post '{post.get('key')}' is not available: {post.get('reason') or 'no text'}")
    return post["text"]


def _send(client, config, device_id):
    r = driver.send_direct(device_id, config.get("to"), _text(config), dry=_dry(config))
    return f"{'Dry run' if r['dry_run'] else 'Sent'} to +{r['phone']} via {r['adapter']} (v{r['version']})"


def _post_channel(client, config, device_id):
    r = driver.post_channel(device_id, _text(config), channel=config.get("channel") or None,
                            dry=_dry(config))
    return f"{'Dry run' if r['dry_run'] else 'Posted'} to channel '{r['channel']}' (v{r['version']})"


def _status(client, config, device_id):
    return driver.status(device_id)


_TEXT = {"type": "text", "label": "Message (blank = today's post from the feed)", "required": False}
_KEY = {"type": "text", "label": "Feed post key (blank = configured)", "required": False}
_DRY = {"type": "text", "label": "Dry run: config / yes / no", "required": False}


def register():
    return {
        "whatsapp_send": {
            "label": "WhatsApp: Send message",
            "category": "WhatsApp",
            "config": {
                "to": {"type": "text", "label": "Phone (country code first)", "required": True},
                "text": _TEXT, "post_key": _KEY, "dry_run": _DRY,
            },
            "execute": _send,
        },
        "whatsapp_post_channel": {
            "label": "WhatsApp: Post to channel",
            "category": "WhatsApp",
            "config": {
                "channel": {"type": "text", "label": "Channel name (blank = configured)", "required": False},
                "text": _TEXT, "post_key": _KEY, "dry_run": _DRY,
            },
            "execute": _post_channel,
        },
        "whatsapp_status": {
            "label": "WhatsApp: Status",
            "category": "WhatsApp",
            "config": {
                "store_as": {"type": "text", "label": "Store result as variable", "required": False},
            },
            "execute": _status,
        },
    }
