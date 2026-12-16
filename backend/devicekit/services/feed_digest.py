"""Freeze an ordered selection from a workspace inbox for local review."""
import hashlib
import time

from devicekit.db import session_scope
from devicekit.models.automation import FeedArticle, FeedDigest
from devicekit.services.feed_connections import article_view, _check, _source
from devicekit.services.run_outcomes import BlockRun
from devicekit.services.run_reviews import owner_scope


def _prepare(config, *, preview):
    from devicekit.services.workflow_screen import current_owner_scope
    scope = current_owner_scope()
    if scope is None:
        raise BlockRun("feed_binding_required", "Start the saved workflow to prepare its workspace digest.")
    now = time.time()
    with session_scope() as s:
        source = _source(s, scope, config.get("source_id"), lock=True)
        _check(source, config.get("source_revision"))
        rows = (s.query(FeedArticle.item_key).filter_by(source_id=source.id)
                .filter(FeedArticle.received_at >= now - 86400)
                .order_by(FeedArticle.received_at.desc(), FeedArticle.published_at.desc(), FeedArticle.item_key)
                .limit(20))
        keys = [key for key, in rows]
        if preview or not keys:
            return {"count": len(keys), "preview": preview}
        # Each article key is a fixed-length SHA-256 hex string. Repeated requests
        # for the same ordered selection resolve to the same row under the source lock.
        digest_id = hashlib.sha256("".join(keys).encode("ascii")).hexdigest()
        if not s.get(FeedDigest, (source.id, digest_id)):
            s.add(FeedDigest(source_id=source.id, id=digest_id, item_keys=keys, created_at=now))
        return {"count": len(keys), "digest_id": digest_id, "source_id": source.id}


def prepare(client, config, device):
    return _prepare(config, preview=False)


def rehearse(client, config, device):
    return _prepare(config, preview=True)


def listing(workspace, source_id):
    with session_scope() as s:
        source = _source(s, owner_scope(workspace), source_id)
        query = (s.query(FeedDigest).filter_by(source_id=source.id)
                 .order_by(FeedDigest.created_at.desc(), FeedDigest.id).limit(30))
        return [{"id": row.id, "created_at": row.created_at, "count": len(row.item_keys)} for row in query]


def read(workspace, source_id, digest_id):
    with session_scope() as s:
        source = _source(s, owner_scope(workspace), source_id)
        digest = s.get(FeedDigest, (source.id, digest_id))
        if not digest:
            raise LookupError("Unknown digest in this connection.")
        rows = s.query(FeedArticle).filter_by(source_id=source.id).filter(FeedArticle.item_key.in_(digest.item_keys))
        by_key = {row.item_key: article_view(row) for row in rows}
        return {"id": digest.id, "source": source.name, "created_at": digest.created_at,
                "items": [by_key[key] for key in digest.item_keys if key in by_key]}
