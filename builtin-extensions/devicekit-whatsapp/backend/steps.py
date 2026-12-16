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
    key = config.get("post_key") or driver.post_key()
    post, report = driver.read_edition(key, require_date=key == "piezas" and _dry(config) is True)
    driver.require_edition(report)
    return post["text"]


def _prepare_text(config):
    return {**config, "text": _text(config)}


def _prepare_channel_rehearsal(config):
    return _prepare_text({**config, "dry_run": "yes"})


def _rehearse_channel(client, config, device_id):
    result = driver.post_channel(device_id, config["text"], channel=config.get("channel") or None, dry=True)
    if not result["dry_run"]:
        raise ValueError("The adapter could not confirm the channel rehearsal.")
    return {"draft_cleared": True, "sent": False, "app_version": result["version"], "adapter": result["adapter"]}


def _check_edition(client, config, device_id):
    _, report = driver.read_edition(config.get("post_key") or None, require_date=True)
    driver.require_edition(report)
    return report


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
        "whatsapp_check_edition": {
            "label": "Check feed edition", "category": "WhatsApp",
            "config": {"post_key": _KEY}, "execute": _check_edition, "execution_target": "host",
            "output_schema": {"type": "object", "properties": {key: {"type": "string"}
                              for key in ("key", "state", "expected_day", "source_day", "message")},
                              "required": ["key", "state", "expected_day", "source_day", "message"],
                              "additionalProperties": False},
            "rehearse": _check_edition, "rehearsal_description": "Read the feed and verify the local edition date.",
        },
        "whatsapp_send": {
            "label": "WhatsApp: Send message",
            "category": "WhatsApp",
            "config": {
                "to": {"type": "text", "label": "Phone (country code first)", "required": True},
                "text": _TEXT, "post_key": _KEY, "dry_run": _DRY,
            },
            "prepare": _prepare_text, "execute": _send,
        },
        "whatsapp_post_channel": {
            "label": "WhatsApp: Post to channel",
            "category": "WhatsApp",
            "config": {
                "channel": {"type": "text", "label": "Channel name (blank = configured)", "required": False},
                "text": _TEXT, "post_key": _KEY, "dry_run": _DRY,
            },
            "prepare": _prepare_text, "execute": _post_channel,
            "rehearse": _rehearse_channel, "prepare_rehearsal": _prepare_channel_rehearsal,
            "rehearsal_description": "Open the channel, type the draft, then verify that the composer is empty after clearing it. Send stays untouched.",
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
