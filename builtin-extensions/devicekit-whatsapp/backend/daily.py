"""The daily send, ticked every 5 minutes by the ``devicekit-whatsapp-daily`` schedule.

Each tick: is daily sending on, is it past today's send time (in the configured time zone) and
still inside the catch-up window, which targets have not had today's post yet. Only then is the
feed fetched and the phone touched. The ledger makes a tick idempotent:

- ``sent`` / ``unverified``: done for the day. An unverified send is never retried, because the
  message may be out already; it raises a notification instead.
- ``dry_run``: done for the day while dry run is on.
- ``failed`` (refused before the Send tap): retried on the next tick inside the window; only the
  first failure of the day notifies.

Ticking (rather than a cron at the send time) means a PC that slept through 7:00 still sends when
it wakes, as long as it is inside ``catch_up_minutes``.
"""
import threading
from datetime import datetime, timedelta, timezone

import devicekit_sdk
from devicekit_sdk import appdriver

from . import adapters, driver, models

SLUG = "devicekit-whatsapp"
FAILED_EVENT = "whatsapp.send.failed"
log = devicekit_sdk.logger(SLUG)

_lock = threading.Lock()


def zone(name=None):
    name = (name or driver.cfg().get("timezone") or driver.DEFAULT_TIMEZONE).strip()
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        from dateutil import tz          # Windows without tzdata: dateutil ships its own zone files
        found = tz.gettz(name)
        if found is None:
            raise ValueError(f"unknown time zone '{name}'")
        return found


def send_time():
    raw = str(driver.cfg().get("send_time") or driver.DEFAULT_SEND_TIME).strip()
    try:
        hh, mm = raw.split(":")
        h, m = int(hh), int(mm)
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except ValueError:
        pass
    raise ValueError(f"send_time '{raw}' is not HH:MM")


def catch_up_minutes():
    try:
        return max(0, int(driver.cfg().get("catch_up_minutes") or driver.DEFAULT_CATCH_UP_MINUTES))
    except (TypeError, ValueError):
        return driver.DEFAULT_CATCH_UP_MINUTES


def window(now=None):
    """(local now, today's send time, end of the catch-up window), all in the configured zone."""
    tz = zone()
    local_now = (now or datetime.now(timezone.utc)).astimezone(tz)
    h, m = send_time()
    start = local_now.replace(hour=h, minute=m, second=0, microsecond=0)
    return local_now, start, start + timedelta(minutes=catch_up_minutes())


def targets():
    out = [{"target": r["phone"], "name": r["name"], "kind": "direct", "phone": r["phone"]}
           for r in driver.parse_recipients()]
    if driver.truthy(driver.cfg().get("post_to_channel")) and driver.channel_name():
        name = driver.channel_name()
        out.append({"target": f"channel:{name}", "name": name, "kind": "channel"})
    return out


def _notify_failure(day, key, t, status, detail):
    log.error(f"WhatsApp {status} for {t['name'] or t['target']}: {detail}")
    try:
        devicekit_sdk.notify.send(FAILED_EVENT, data={
            "target": t["name"] or t["target"], "status": status, "detail": detail,
            "day": day, "post_key": key}, severity="error")
    except Exception:
        pass


def run(force=False, now=None):
    """One tick. ``force`` skips the enabled flag and the time window (the ledger still applies),
    which is what the run-now route uses."""
    if not _lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        return _run(force, now)
    finally:
        _lock.release()


def _run(force, now):
    c = driver.cfg()
    if not force and not driver.truthy(c.get("daily_enabled")):
        return {"status": "disabled"}
    local_now, start, end = window(now)
    if not force and local_now < start:
        return {"status": "waiting", "send_at": start.isoformat()}
    if not force and local_now > end:
        return {"status": "window_closed", "send_at": start.isoformat(), "until": end.isoformat()}

    day, key, dry = local_now.date().isoformat(), driver.post_key(), driver.dry_run()
    pending = [t for t in targets() if not models.done_today(day, key, t["target"], dry_run=dry)]
    if not pending:
        return {"status": "done", "day": day, "post_key": key}

    post, report = driver.read_edition(key, now=local_now)
    if report["state"] not in ("current", "undated"):
        status = "not_available" if report["state"] == "post_unavailable" else report["state"]
        return {"status": status, "day": day, "post_key": key, "reason": report["message"]}

    device_id = driver.resolve_device()
    results = []
    for t in pending:
        version = ""
        attempt = None
        def reserve(app_version):
            nonlocal attempt
            attempt = models.reserve_submission(day, key, t["target"], name=t["name"],
                                                device_id=device_id, app_version=app_version)
        try:
            if t["kind"] == "channel":
                r = driver.post_channel(device_id, post["text"], channel=t["name"], dry=dry, before_send=reserve)
            else:
                r = driver.send_direct(device_id, t["phone"], post["text"], dry=dry, before_send=reserve)
            version = r["version"]
            status, detail = ("dry_run" if r["dry_run"] else "sent"), "; ".join(r["steps"])
        except models.AlreadySubmitted:
            continue
        except adapters.SendUnverified as e:
            status, detail = "unverified", str(e)
            _notify_failure(day, key, t, status, detail)
        except Exception as e:  # noqa: BLE001 - one target must not stop the others
            status, detail = ("unverified" if attempt else "failed"), str(e)
            if attempt or not models.failed_before(day, key, t["target"]):
                _notify_failure(day, key, t, status, detail)
        if attempt:
            models.finish_submission(attempt, status, detail)
        else:
            models.record(day, key, t["target"], name=t["name"], status=status, detail=detail,
                          device_id=device_id, app_version=version)
        results.append({"target": t["name"] or t["target"], "status": status, "detail": detail})
        if status == "unverified":
            break  # the phone is in an unknown state: stop until someone looks
    return {"status": "ran", "day": day, "post_key": key, "dry_run": dry, "results": results}


def tick(job=None):
    """Job handler for ``devicekit_whatsapp.tick``."""
    try:
        return run()
    except (ValueError, LookupError, RuntimeError, appdriver.AppDriverError) as e:
        log.error(f"WhatsApp daily tick: {e}")
        return {"status": "error", "error": str(e)}
