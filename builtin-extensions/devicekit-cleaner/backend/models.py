"""Data model for devicekit-cleaner. All three tables are dropped by ``uninstall --purge``.

- ``..._history``: one row per app the cleaner acted on, written *before* it acts, so a crash in
  the middle still leaves a trace.
- ``..._keep``: apps the user told the cleaner to leave alone, on every phone.
- ``..._checks``: what the weekly check already knew about each phone.
"""
import json
import time
import uuid

from sqlalchemy import Table, Column, String, Float, Integer, Text, delete, insert, select, update

import devicekit_sdk

PREFIX = "ext_devicekit_cleaner_"
EVENT = "cleaner.self_installed"


def _table(name, *columns):
    md = devicekit_sdk.db.Base.metadata
    full = PREFIX + name
    return md.tables[full] if full in md.tables else Table(full, md, *columns)


def history():
    return _table(
        "history",
        Column("id", String, primary_key=True),
        Column("device_id", String, index=True),
        Column("package", String),
        Column("name", String),
        Column("action", String),                 # uninstall | switch_off
        Column("status", String),                 # started | done | failed | unconfirmed
        Column("detail", Text),
        Column("installer", String),
        Column("size_bytes", Integer),
        Column("created_at", Float),
        Column("undone_at", Float))


def keep():
    return _table(
        "keep",
        Column("package", String, primary_key=True),
        Column("name", String),
        Column("added_at", Float))


def checks():
    return _table(
        "checks",
        Column("device_id", String, primary_key=True),
        Column("checked_at", Float),
        Column("known", Text))                    # JSON: {package: first_install}


def register(db):
    """Runs at every activation: define the tables and the weekly check's notification."""
    for table in (history, keep, checks):
        table()
    db.create_all()
    devicekit_sdk.notify.register_event(
        EVENT, "New apps on {device_name} that nobody opened", severity="warning",
        category="device",
        body="{names}. They probably installed themselves. Open the Cleaner to look at them.",
        deep_link="/x/cleaner")


def _rows(query):
    with devicekit_sdk.db.session() as s:
        return [dict(r) for r in s.execute(query).mappings().all()]


def _run(statement):
    with devicekit_sdk.db.session() as s:
        s.execute(statement)


# --------------------------------------------------------------------- history
def start(device_id, app, action):
    row_id = uuid.uuid4().hex
    _run(insert(history()).values(
        id=row_id, device_id=device_id, package=app["package"], name=app["name"], action=action,
        status="started", detail="", installer=app["installer"], size_bytes=app["size"],
        created_at=time.time()))
    return row_id


def finish(row_id, status, detail=""):
    t = history()
    _run(update(t).where(t.c.id == row_id).values(status=status, detail=str(detail)[:1000]))


def mark_undone(row_id):
    t = history()
    _run(update(t).where(t.c.id == row_id).values(undone_at=time.time()))


def history_row(row_id):
    t = history()
    return next(iter(_rows(select(t).where(t.c.id == row_id))), None)


def history_for(device_id, limit=200):
    t = history()
    return _rows(select(t).where(t.c.device_id == device_id)
                 .order_by(t.c.created_at.desc()).limit(limit))


# ------------------------------------------------------------------------ keep
def kept():
    t = keep()
    return _rows(select(t).order_by(t.c.name))


def add_kept(package, name=""):
    remove_kept(package)
    _run(insert(keep()).values(package=package, name=name or package, added_at=time.time()))


def remove_kept(package):
    t = keep()
    _run(delete(t).where(t.c.package == package))


# ---------------------------------------------------------------- weekly check
def last_check(device_id):
    t = checks()
    row = next(iter(_rows(select(t).where(t.c.device_id == device_id))), None)
    return {"checked_at": row["checked_at"], "known": json.loads(row["known"] or "{}")} if row else None


def save_check(device_id, known):
    t = checks()
    _run(delete(t).where(t.c.device_id == device_id))
    _run(insert(t).values(device_id=device_id, checked_at=time.time(), known=json.dumps(known)))
