"""Local inbox for links shared by a person. Only the canonical post ID is retained."""
import re
import time
from urllib.parse import urlsplit

from sqlalchemy.exc import IntegrityError

from devicekit.db import session_scope
from devicekit.models.automation import SharedPost
from devicekit.services.run_reviews import owner_scope


_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com", "mobile.x.com"}
_PATH = re.compile(r"/(?:[A-Za-z0-9_]{1,15}|i/web)/status/([1-9][0-9]{0,19})/?")


def post_id(url):
    if not isinstance(url, str) or len(url) > 2048 or not url.strip().isprintable():
        raise ValueError("Enter a link to an X post.")
    parts = urlsplit(url.strip())
    match = _PATH.fullmatch(parts.path)
    if parts.scheme != "https" or parts.netloc.lower() not in _HOSTS or not match:
        raise ValueError("Use a direct https link to a post on x.com or twitter.com.")
    return match[1]


def optional_id(url):
    try:
        return post_id(url)
    except ValueError:
        return None


def offer(session, scope, keys, topic, now, *, preview=False):
    """Insert canonical post IDs once, preserving the topic and dismissal of earlier offers."""
    keys = sorted(set(keys))
    if not keys:
        return 0
    if preview:
        return len(keys) - session.query(SharedPost).filter(
            SharedPost.owner_scope == scope, SharedPost.post_id.in_(keys)).count()
    added = 0
    for key in keys:
        try:
            with session.begin_nested():
                session.add(SharedPost(owner_scope=scope, post_id=key, topic=topic, created_at=now))
                session.flush()
            added += 1
        except IntegrityError:
            if session.get(SharedPost, (scope, key)) is None:
                raise
    return added


def collect(workspace, url, topic):
    key = post_id(url)
    if not isinstance(topic, str) or len(topic.strip()) > 80 or (topic.strip() and not topic.strip().isprintable()):
        raise ValueError("Use a topic of up to 80 printable characters.")
    scope = owner_scope(workspace)
    try:
        with session_scope() as s:
            row = SharedPost(owner_scope=scope, post_id=key, topic=topic.strip(), created_at=time.time())
            s.add(row)
            s.flush()
            return row.to_dict(), True
    except IntegrityError:
        with session_scope() as s:
            existing = s.get(SharedPost, (scope, key))
            if existing is None:
                raise
            return existing.to_dict(), False


def listing(workspace, state, limit, offset):
    if state not in ("inbox", "dismissed") or not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Choose inbox or dismissed, a limit of 1 to 100 and a nonnegative offset.")
    with session_scope() as s:
        q = s.query(SharedPost).filter_by(owner_scope=owner_scope(workspace), dismissed=state == "dismissed")
        rows = q.order_by(SharedPost.created_at.desc(), SharedPost.post_id).offset(offset).limit(limit)
        return {"items": [r.to_dict() for r in rows], "count": q.count()}


def dismiss(workspace, key):
    with session_scope() as s:
        row = s.get(SharedPost, (owner_scope(workspace), key))
        if row is None:
            raise LookupError("Unknown shared post.")
        row.dismissed = True
        return row.to_dict()


def digest(workspace):
    page = listing(workspace, "inbox", 20, 0)
    groups = {}
    for item in page["items"]:
        groups.setdefault(item["topic"], []).append(item["url"])
    return {"groups": [{"topic": topic, "links": links} for topic, links in groups.items()],
            "included": len(page["items"]), "total": page["count"]}
