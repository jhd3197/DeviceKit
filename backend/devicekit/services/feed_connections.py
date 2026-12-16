"""Workspace-owned feed bindings, bounded polling, and a deduplicated local inbox."""
from copy import deepcopy
from contextlib import nullcontext
import re
import time
import uuid

from sqlalchemy import and_, func, or_

from devicekit.db import lock_for_edit, session_scope
from devicekit.models.automation import FeedArticle, FeedConnection
from devicekit.models.secret_vault import Secret, Vault
from devicekit.notifications.crypto import decrypt, is_encrypted
from devicekit.services import feed_documents, feed_transport, source_intake
from devicekit.services.run_outcomes import BlockRun, SkipRun
from devicekit.services.run_reviews import owner_scope
from devicekit.services.template_catalog import ReviewChanged

ACTION = "collect_feed_items"
ACTIONS = (ACTION, "prepare_feed_digest", "collect_reader_reminders")


def has_local_reference(doc):
    """Explicit feed bindings and child calls may read another workspace's local source."""
    if not isinstance(doc, dict):
        return False
    graph = doc.get("graph")
    sequence = (graph if isinstance(graph, dict) else doc).get("nodes", doc.get("steps") or [])
    if not isinstance(sequence, list):
        return False
    return any(isinstance(step, dict) and isinstance(step.get("type"), str) and
               (step["type"].removeprefix("dk.") in (*ACTIONS, "propose_workflow", "check_paired_agent", "check_agent_reader_item")
                or step["type"] in ("call-flow", "dk.device-fan-out"))
               for step in sequence)


def _source(session, scope, source_id, *, lock=False):
    if not isinstance(source_id, str) or len(source_id) > 64:
        raise ValueError("Choose a feed connection from this workspace.")
    query = session.query(FeedConnection).filter_by(id=source_id, owner_scope=scope)
    row = (lock_for_edit(session, query) if lock else query).one_or_none()
    if not row:
        raise ValueError("Choose a feed connection from this workspace.")
    return row


def _secret(session, scope, secret_id):
    if not isinstance(secret_id, str):
        raise ValueError("Choose a local vault credential.")
    workspace = None if scope == "global" else scope.removeprefix("workspace:")
    row = (session.query(Secret).join(Vault, Vault.id == Secret.vault_id)
           .filter(Vault.workspace_id == workspace, Secret.id == secret_id).one_or_none())
    if not row or row.is_expired() or not is_encrypted(row.value):
        raise ValueError("The source's vault credential is missing, expired or unavailable.")
    return row


def _view(row):
    host = source_intake.KINDS[row.kind] if row.kind in source_intake.KINDS else feed_transport.endpoint(row.url)[0]
    return {"id": row.id, "name": row.name, "host": host,
            "kind": row.kind, "uses_vault": bool(row.secret_id), "enabled": row.enabled, "revision": row.revision,
            "min_interval_minutes": row.min_interval_minutes, "max_age_hours": row.max_age_hours,
            "last_attempt_at": row.last_attempt_at, "last_success_at": row.last_success_at}


def choices(session, scope):
    return [_view(row) for row in session.query(FeedConnection).filter_by(owner_scope=scope)
            .order_by(FeedConnection.name, FeedConnection.id)]


def listing(workspace, admin):
    with session_scope() as s:
        response = {"can_manage": admin, "sources": choices(s, owner_scope(workspace))}
        if admin:
            rows = (s.query(Secret.id, Secret.key, Vault.name).join(Vault, Vault.id == Secret.vault_id)
                    .filter(Vault.workspace_id == workspace)
                    .filter((Secret.expires_at.is_(None)) | (Secret.expires_at > time.time()))
                    .order_by(Vault.name, Secret.key))
            response["credentials"] = [{"id": key, "label": f"{vault} / {name}"} for key, name, vault in rows]
        return response


def create(workspace, data):
    if not isinstance(data, dict) or data.keys() - {"name", "url", "kind", "secret_id", "min_interval_minutes", "max_age_hours"}:
        raise ValueError("Expected a feed name, URL and local connection settings.")
    name, url, kind = data.get("name"), data.get("url"), data.get("kind")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or kind not in ("rss", "json", *source_intake.KINDS):
        raise ValueError("Choose a name, up to 80 characters, and a supported feed format.")
    if kind in source_intake.KINDS:
        if url or data.get("secret_id"):
            raise ValueError("Incoming connections receive selected items. Omit the feed URL and vault credential.")
        url = ""
    else:
        feed_transport.endpoint(url)
    age, interval = data.get("max_age_hours"), data.get("min_interval_minutes", 15)
    if age is not None and (type(age) is not int or not 1 <= age <= 8760):
        raise ValueError("Maximum age must be between 1 and 8760 hours.")
    if type(interval) is not int or not 1 <= interval <= 1440:
        raise ValueError("Use a minimum polling interval from 1 to 1440 minutes.")
    scope = owner_scope(workspace)
    with session_scope() as s:
        secret = data.get("secret_id")
        if secret is not None:
            _secret(s, scope, secret)
        row = FeedConnection(id=str(uuid.uuid4()), owner_scope=scope, name=name.strip(), url=url, kind=kind,
                             secret_id=secret, max_age_hours=age, min_interval_minutes=interval, enabled=True, revision=1)
        s.add(row)
        if kind in source_intake.KINDS:
            from devicekit.models.automation import SourceIntake
            s.flush()
            s.add(SourceIntake(source_id=row.id))
        return _view(row)


def set_enabled(workspace, source_id, data):
    if (not isinstance(data, dict) or set(data) != {"enabled", "revision"} or type(data["enabled"]) is not bool
            or type(data["revision"]) is not int):
        raise ValueError("Choose a state and supply the reviewed connection revision.")
    with session_scope() as s:
        row = _source(s, owner_scope(workspace), source_id, lock=True)
        if row.revision != data["revision"]:
            raise ReviewChanged("The connection changed. Refresh its details.")
        if row.enabled != data["enabled"]:
            row.enabled = data["enabled"]
            row.revision += 1
            row.lease = row.lease_until = None
            if not row.enabled:
                source_intake.invalidate(s, row)
        return _view(row)


def binding(session, workspace, key, expected_kind=None):
    row = _source(session, owner_scope(workspace), key)
    if not row.enabled:
        raise ValueError("The selected feed connection is disabled.")
    if expected_kind and row.kind != expected_kind:
        raise ValueError("Choose a Reader reminders connection for this action.")
    if row.secret_id:
        _secret(session, row.owner_scope, row.secret_id)
    return row.revision


def pin(doc, session=None):
    sequence = (doc.get("graph") or {}).get("nodes", doc.get("steps") or [])
    positions = [i for i, step in enumerate(sequence) if str(step.get("type")).removeprefix("dk.") in ACTIONS]
    if not positions:
        return doc
    doc = deepcopy(doc)
    sequence = (doc.get("graph") or {}).get("nodes", doc.get("steps") or [])
    with (nullcontext(session) if session is not None else session_scope()) as s:
        for i in positions:
            config = sequence[i].setdefault("config", {})
            kind = sequence[i]["type"].removeprefix("dk.")
            revision = binding(s, doc.get("workspace_id"), config.get("source_id"),
                               "reader-reminders" if kind == "collect_reader_reminders" else None)
            if "source_revision" in config and config["source_revision"] != revision:
                raise ReviewChanged("Review the template's feed binding before its next run.")
            config["source_revision"] = revision
    return doc


def article_view(row):
    return {"id": row.item_key, "title": row.title, "url": row.url, "published_at": row.published_at,
            "received_at": row.received_at}


def articles(workspace, source_id, limit, offset, cursor=None):
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Use a limit from 1 to 100 and a nonnegative offset.")
    with session_scope() as s:
        source = _source(s, owner_scope(workspace), source_id)
        query = s.query(FeedArticle).filter_by(source_id=source.id)
        count = query.count()
        # A missing publication date sorts below all dates accepted by datetime.
        published = func.coalesce(FeedArticle.published_at, -1e12)
        if cursor is not None:
            if offset or not re.fullmatch("[a-f0-9]{64}", cursor):
                raise ValueError("Use a valid item cursor from this connection with no offset.")
            pivot = s.get(FeedArticle, (source.id, cursor))
            if not pivot:
                raise ValueError("The item cursor is unavailable in this connection.")
            date = pivot.published_at if pivot.published_at is not None else -1e12
            query = query.filter(or_(
                FeedArticle.received_at < pivot.received_at,
                and_(FeedArticle.received_at == pivot.received_at, published < date),
                and_(FeedArticle.received_at == pivot.received_at, published == date, FeedArticle.item_key > cursor)))
        rows = (query.order_by(FeedArticle.received_at.desc(), published.desc(), FeedArticle.item_key)
                .offset(offset).limit(limit + 1).all())
        return {"count": count, "items": [article_view(r) for r in rows[:limit]],
                "next_cursor": rows[limit-1].item_key if len(rows) > limit else None}


def _check(row, revision):
    if not row.enabled or row.revision != revision:
        raise BlockRun("feed_changed", "Review the feed connection before running this workflow.")


def publish_entries(session, source, entries, now, rehearse):
    keys = [item["key"] for item in entries]
    seen = {k for k, in session.query(FeedArticle.item_key).filter_by(source_id=source.id).filter(FeedArticle.item_key.in_(keys))}
    fresh = [item for item in entries if item["key"] not in seen]
    if not rehearse:
        for item in fresh:
            session.add(FeedArticle(source_id=source.id, item_key=item["key"], title=item["title"], url=item["url"],
                                    published_at=item["published_at"], received_at=now))
    return {"would_collect" if rehearse else "collected":len(fresh),"already_seen":len(seen)}


def _poll(config, rehearse):
    from devicekit.services.workflow_screen import current_owner_scope
    scope = current_owner_scope()
    if scope is None:
        raise BlockRun("feed_binding_required", "Start the saved workflow to use its workspace feed connection.")
    key, revision = config.get("source_id"), config.get("source_revision")
    lease = str(uuid.uuid4())
    now = time.time()
    try:
        with session_scope() as s:
            row = _source(s, scope, key, lock=True)
            _check(row, revision)
            if row.lease and row.lease_until > now:
                raise SkipRun("feed_busy", "This source already has a poll in progress.")
            if row.last_attempt_at is not None and now < row.last_attempt_at + 60 * row.min_interval_minutes:
                raise SkipRun("feed_rate_limit", "This source is within its minimum polling interval.")
            if row.kind == "reader-reminders":
                raise BlockRun("reader_phone_required","Use the Reader reminders workflow on its assigned phone.")
            if row.kind in source_intake.KINDS:
                return source_intake.collect(s, row, now, rehearse)
            credential = encrypted = None
            if row.secret_id:
                encrypted = _secret(s, scope, row.secret_id).value
                credential = decrypt(encrypted)
                if not credential:
                    raise ValueError("The source's vault credential could not be read.")
            url, kind, age = row.url, row.kind, row.max_age_hours
            row.lease, row.lease_until, row.last_attempt_at = lease, now + 60, now
        try:
            raw = feed_transport.fetch(url, credential)
            entries, details = feed_documents.read(raw, kind, url, now=time.time(), max_age_hours=age, credential=credential)
            with session_scope() as s:
                row = _source(s, scope, key, lock=True)
                _check(row, revision)
                if row.lease != lease or row.lease_until < time.time():
                    raise BlockRun("feed_changed", "The source poll expired. Review before trying again.")
                if row.secret_id and _secret(s, scope, row.secret_id).value != encrypted:
                    raise BlockRun("feed_changed", "The vault credential changed while reading the feed.")
                counts = publish_entries(s,row,entries,now,rehearse)
                row.last_success_at = time.time()
                return {**counts, **details}
        finally:
            with session_scope() as s:
                s.query(FeedConnection).filter_by(id=key, lease=lease).update(
                    {"lease": None, "lease_until": None}, synchronize_session=False)
    except ValueError as exc:
        raise BlockRun("feed_unavailable", str(exc)) from None


def collect(client, config, device):
    return _poll(config, False)


def rehearse(client, config, device):
    return _poll(config, True)
