"""The optional weekly check. Off by default, and it only ever sends a notification.

The schedule ticks once a day so a phone that was unplugged on the day is looked at on the next
one; each phone is still checked at most once a week. The first check only records what is there.
"""
import time

import devicekit_sdk

from . import cleaner, models, phone

SLUG = "devicekit-cleaner"
log = devicekit_sdk.logger(SLUG)
WEEK = 7 * 86400


def _truthy(value):
    return value is True or str(value).strip().lower() in ("1", "true", "yes", "on")


def check(device_id):
    """Names of the apps that installed themselves since the last check of this phone."""
    snap = cleaner.snapshot(device_id)
    offered, _ = cleaner.judge(snap)
    now_there = {p: snap["apps"][p]["first_install"] for p, v in offered.items()
                 if v["group"] == "self_installed"}
    before = models.last_check(device_id)
    models.save_check(device_id, now_there)
    if before is None:
        return []
    fresh = [snap["apps"][p]["name"] for p, when in now_there.items()
             if before["known"].get(p) != when]
    if fresh:
        devicekit_sdk.notify.send(
            models.EVENT, data={"device_name": snap["model"], "names": ", ".join(sorted(fresh)),
                                "count": len(fresh)},
            subject_type="device", subject_id=device_id)
    return fresh


def tick(job=None):
    if not _truthy(devicekit_sdk.config(SLUG).get("weekly_check")):
        return {"skipped": "the weekly check is off"}
    out = {}
    for device_id in phone.connected():
        before = models.last_check(device_id)
        if before and time.time() - before["checked_at"] < WEEK - 3600:
            continue
        try:
            out[device_id] = check(device_id)
        except (phone.PhoneError, LookupError) as e:
            log.warning("Weekly check skipped a phone: %s", e)
    return {"checked": out}
