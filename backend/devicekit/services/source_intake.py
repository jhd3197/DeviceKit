"""Stage explicit source deliveries, then atomically publish them through the normal feed worker."""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import secrets
import time

from devicekit.db import lock_for_edit, session_scope
from devicekit.models.automation import FeedArticle, FeedConnection, SourceIntake, SourcePendingItem
from devicekit.services import feed_documents, shared_posts
from devicekit.services.run_reviews import owner_scope
from devicekit.services.template_catalog import ReviewChanged

SHARES = ("share", "share-review")
KINDS = {"file": "Selected file", "share": "Shared item", "share-review": "Shared links with X review",
         "webhook": "Incoming webhook", "reader-reminders": "Reader reminders"}
MAX_PENDING = 1000
MAX_DELIVERIES = 30


class IntakeFull(ValueError):
    pass


class DeliveryDenied(ValueError):
    pass


def _intake(session, source):
    row = session.get(SourceIntake, source.id)
    if row is None or source.kind not in KINDS:
        raise ValueError("Choose a local file, share or webhook connection.")
    return row


def status(workspace, source_id):
    from devicekit.services.feed_connections import _source
    with session_scope() as session:
        source = _source(session, owner_scope(workspace), source_id)
        intake = _intake(session, source)
        return {"pending": session.query(SourcePendingItem).filter_by(source_id=source_id).count(),
                "key_generation": intake.key_generation, "key_expires_at": intake.key_expires_at,
                "accepting_webhooks": bool(source.enabled and intake.key_hash and intake.key_expires_at > time.time())}


def grant(workspace, source_id, data):
    from devicekit.services.feed_connections import _source
    if (not isinstance(data, dict) or set(data) != {"generation", "hours"} or type(data["generation"]) is not int
            or type(data["hours"]) is not int or not 0 <= data["hours"] <= 720):
        raise ValueError("Use the reviewed grant generation and a lifetime from 1 to 720 hours, or zero to revoke.")
    with session_scope() as session:
        source = _source(session, owner_scope(workspace), source_id, lock=True)
        intake = _intake(session, source)
        if source.kind != "webhook" or (not source.enabled and data["hours"]):
            raise ValueError("Enable a webhook connection before issuing its delivery key.")
        if intake.key_generation != data["generation"]:
            raise ReviewChanged("The delivery key changed. Refresh this connection.")
        token = secrets.token_urlsafe(32) if data["hours"] else None
        intake.key_generation += 1
        intake.key_hash = hashlib.sha256(token.encode()).hexdigest() if token else None
        intake.key_expires_at = time.time() + data["hours"] * 3600 if token else None
        return {"token": token, "generation": intake.key_generation, "expires_at": intake.key_expires_at,
                "path": "/hooks/sources/" + source_id}


def invalidate(session, source):
    if source.kind == "webhook":
        intake = _intake(session, source)
        intake.key_hash = intake.key_expires_at = None
        intake.key_generation += 1


def _authorized(session, source_id, token, lock=False):
    denied = DeliveryDenied("The delivery key is invalid or expired.")
    if not isinstance(token, str) or len(token) != 43 or not token.isascii():
        raise denied
    query = session.query(FeedConnection).filter_by(id=source_id, kind="webhook", enabled=True)
    source = (lock_for_edit(session, query) if lock else query).one_or_none()
    row = session.get(SourceIntake, source_id) if source else None
    if (not row or not row.key_hash or row.key_expires_at <= time.time()
            or not hmac.compare_digest(row.key_hash, hashlib.sha256(token.encode()).hexdigest())):
        raise denied
    return source, row


def authorize(source_id, token):
    with session_scope() as session:
        _authorized(session, source_id, token)


def _entry(data, source, now):
    if not isinstance(data, dict) or data.keys() - {"id", "title", "url", "published_at"}:
        raise ValueError("Supply an item ID, title and optional absolute web URL and publication date.")
    if not isinstance(data.get("id"), str) or not data["id"].strip():
        raise ValueError("Supply a stable item ID for duplicate detection.")
    if "url" in data and (not isinstance(data["url"], str) or feed_documents._link("", data["url"]) != data["url"]):
        raise ValueError("Use an absolute HTTP or HTTPS item URL.")
    supplied_date = data.get("published_at")
    if source.kind == "webhook" and source.max_age_hours and supplied_date is None:
        raise ValueError("This webhook requires a publication date to check item freshness.")
    if supplied_date is not None and feed_documents._published(supplied_date) is None:
        raise ValueError("Use a publication date with an explicit time zone.")
    stamp = supplied_date or datetime.fromtimestamp(now, timezone.utc).isoformat()
    rows = [(data.get("id"), data.get("title"), data.get("url"), stamp)]
    if source.kind == "share-review" and (post := shared_posts.optional_id(data.get("url"))):
        rows = [("x-post/" + post, "X post " + post, "https://x.com/i/web/status/" + post, stamp)]
    entries, report = feed_documents.normalize(rows, "", now=now, max_age_hours=source.max_age_hours)
    if report["skipped"]["invalid"]:
        raise ValueError("Provide a valid item ID and title.")
    return entries, report


def _stage(session, source, intake, entries, report, now):
    if intake.window_start is None or now >= intake.window_start + 60:
        intake.window_start, intake.window_count = now, 0
    if intake.window_count >= MAX_DELIVERIES:
        raise IntakeFull("This connection has reached its delivery limit. Try again in one minute.")
    intake.window_count += 1
    keys = [entry["key"] for entry in entries]
    seen = set()
    for model in (FeedArticle, SourcePendingItem):
        seen.update(key for key, in session.query(model.item_key).filter_by(source_id=source.id).filter(model.item_key.in_(keys)))
    fresh = [e for e in entries if e["key"] not in seen]
    pending = session.query(SourcePendingItem).filter_by(source_id=source.id).count()
    if fresh and pending + len(fresh) > MAX_PENDING:
        raise IntakeFull("Collect the pending items before submitting this delivery.")
    for e in fresh:
        session.add(SourcePendingItem(source_id=source.id, item_key=e["key"], title=e["title"], url=e["url"],
                                      published_at=e["published_at"], received_at=now))
    return {"staged": len(fresh), "already_seen": len(seen), "pending": pending + len(fresh), **report}


def local(workspace, source_id, revision, raw, fmt):
    from devicekit.services.feed_connections import _source
    now = time.time()
    with session_scope() as session:
        source = _source(session, owner_scope(workspace), source_id, lock=True)
        row = _intake(session, source)
        if not source.enabled or type(revision) is not int or revision != source.revision:
            raise ReviewChanged("Refresh the source before submitting this delivery.")
        if source.kind == "file" and fmt in ("rss", "json"):
            entries, report = feed_documents.read(raw, fmt, "", now=now, max_age_hours=source.max_age_hours)
        elif source.kind in SHARES and fmt == "item":
            entries, report = _entry(_json(raw), source, now)
        else:
            raise ValueError("The delivery format does not match this connection.")
        return _stage(session, source, row, entries, report, now)


def _json(raw):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("Supply a valid JSON item.") from None


def webhook(source_id, token, raw):
    now = time.time()
    with session_scope() as session:
        source, row = _authorized(session, source_id, token, lock=True)
        entries, report = _entry(_json(raw), source, now)
        return _stage(session, source, row, entries, report, now)


def collect(session, source, now, rehearse):
    pending = (session.query(SourcePendingItem).filter_by(source_id=source.id)
               .order_by(SourcePendingItem.received_at, SourcePendingItem.item_key)
               .limit(feed_documents.MAX_ITEMS + 1).all())
    count = stale = 0
    posts = []
    for item in pending[:feed_documents.MAX_ITEMS]:
        expired = source.max_age_hours and (item.published_at is None or item.published_at < now - 3600 * source.max_age_hours)
        if expired:
            stale += 1
        else:
            count += 1
            if source.kind == "share-review" and (post := shared_posts.optional_id(item.url)):
                posts.append(post)
            if not rehearse:
                session.add(FeedArticle(source_id=item.source_id, item_key=item.item_key, title=item.title,
                                        url=item.url, published_at=item.published_at, received_at=now))
        if not rehearse:
            session.delete(item)
    if not rehearse:
        source.last_attempt_at = source.last_success_at = now
    review = {}
    if source.kind == "share-review":
        added = shared_posts.offer(session, source.owner_scope, posts, source.name, now, preview=rehearse)
        review = {"would_add_to_review" if rehearse else "added_to_review": added, "already_reviewed": len(set(posts))-added}
    return {"would_collect" if rehearse else "collected": count, "already_seen": 0, **review,
            "skipped": {"stale": stale}, "truncated": len(pending) > feed_documents.MAX_ITEMS}
