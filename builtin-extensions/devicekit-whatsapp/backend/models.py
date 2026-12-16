"""Data model for devicekit-whatsapp.

- ``ext_devicekit_whatsapp_provisioned``: the framework's provisioning ledger (plan 18).
- ``ext_devicekit_whatsapp_sent``: one row per send attempt, keyed by the local ``day``, the feed
  ``post_key`` and the ``target`` (phone digits, or ``channel:<name>``). The daily job reads it to
  never send a post to the same target twice in a day.

Both are namespaced under the slug, so ``uninstall --purge`` drops them.
"""
import time
import uuid
import json

from sqlalchemy import Table, Column, String, Float, Text, Index, select, insert, update
from sqlalchemy.exc import IntegrityError

import devicekit_sdk
from devicekit_sdk import appdriver

SLUG = "devicekit-whatsapp"
_SENT = "ext_devicekit_whatsapp_sent"
_table = None

# A target is done for the day once a row has one of these statuses. ``dry_run`` only counts while
# the extension is still in dry-run mode (see :func:`done_today`).
DONE = ("sending", "sent", "unverified")


class AlreadySubmitted(RuntimeError):
    pass


def register(db):
    """Called at activation. Defines + creates both tables on the shared metadata (idempotent)."""
    global _table
    appdriver.provisioned_table(SLUG)
    md = db.Base.metadata
    if _SENT in md.tables:
        _table = md.tables[_SENT]
    else:
        _table = Table(
            _SENT, md,
            Column("id", String, primary_key=True),
            Column("day", String, index=True),          # YYYY-MM-DD in the configured time zone
            Column("post_key", String),
            Column("target", String),                   # phone digits or channel:<name>
            Column("name", String),
            Column("status", String),                   # sent | dry_run | unverified | failed
            Column("detail", Text),
            Column("device_id", String),
            Column("app_version", String),
            Column("created_at", Float),
            Index(f"ix_{_SENT}_day_target", "day", "post_key", "target"),
        )
    db.create_all()
    return _table


def sent_table():
    if _table is None:
        register(devicekit_sdk.db)
    return _table


def record(day, post_key, target, *, name="", status, detail="", device_id="", app_version=""):
    t = sent_table()
    row = dict(id=uuid.uuid4().hex, day=day, post_key=post_key, target=target, name=name,
               status=status, detail=str(detail or "")[:2000], device_id=device_id,
               app_version=app_version or "", created_at=time.time())
    with devicekit_sdk.db.session() as s:
        s.execute(insert(t).values(**row))
    return row


def rows_for(day, post_key, target):
    t = sent_table()
    with devicekit_sdk.db.session() as s:
        q = select(t).where(t.c.day == day, t.c.post_key == post_key, t.c.target == target)
        return [dict(r) for r in s.execute(q).mappings().all()]


def reserve_submission(day, post_key, target, *, name, device_id, app_version):
    """Persist one intent before Send; the primary key also arbitrates concurrent ticks."""
    t = sent_table()
    key = uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([SLUG, day, post_key, target])).hex
    try:
        with devicekit_sdk.db.session() as s:
            s.execute(insert(t).values(id=key, day=day, post_key=post_key, target=target,
                      name=name, device_id=device_id, app_version=app_version, created_at=time.time(),
                      status="sending", detail="Submission started. Check the destination if confirmation is missing."))
    except IntegrityError as exc:
        if any(row["id"] == key for row in rows_for(day, post_key, target)):
            raise AlreadySubmitted("A submission for this destination was already recorded.") from exc
        raise
    return key


def finish_submission(key, status, detail):
    if status not in ("sent", "unverified"):
        raise ValueError("Invalid submission result")
    t = sent_table()
    with devicekit_sdk.db.session() as s:
        changed = s.execute(update(t).where(t.c.id == key, t.c.status == "sending")
                            .values(status=status, detail=str(detail)[:2000])).rowcount
        if changed != 1:
            raise ValueError("Submission receipt is no longer pending.")


def done_today(day, post_key, target, *, dry_run):
    """True once the target got this post today. A dry-run row counts only in dry-run mode, so
    switching dry run off sends for real the same day."""
    statuses = {r["status"] for r in rows_for(day, post_key, target)}
    if statuses & set(DONE):
        return True
    return bool(dry_run and "dry_run" in statuses)


def failed_before(day, post_key, target):
    return any(r["status"] == "failed" for r in rows_for(day, post_key, target))


def recent(limit=50):
    t = sent_table()
    with devicekit_sdk.db.session() as s:
        q = select(t).order_by(t.c.created_at.desc()).limit(limit)
        return [dict(r) for r in s.execute(q).mappings().all()]
