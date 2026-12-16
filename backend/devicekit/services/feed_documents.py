"""Read bounded RSS, Atom and JSON Feed documents into the same local inbox format."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
from urllib.parse import urljoin, urlsplit
import xml.etree.ElementTree as ET

MAX_BYTES = 512 * 1024
MAX_ITEMS = 200
ATOM = "{http://www.w3.org/2005/Atom}"
DC = "{http://purl.org/dc/elements/1.1/}"


class _Tree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.nodes = self.depth = 0

    def start(self, tag, attrs):
        self.nodes += 1
        self.depth += 1
        if self.nodes > 12000 or self.depth > 40:
            raise ValueError("Feed XML exceeds the supported size or nesting limit.")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)

    def doctype(self, name, public_id, system_id):
        raise ValueError("Feed XML must omit document type declarations.")


def _xml(raw):
    try:
        root = ET.fromstring(raw, parser=ET.XMLParser(target=_Tree()))
    except (ET.ParseError, LookupError):
        raise ValueError("Invalid feed XML.") from None
    if root.tag == ATOM + "feed":
        for entry in root.iterfind(ATOM + "entry"):
            link = next((x.get("href") for x in entry.iterfind(ATOM + "link")
                         if x.get("rel", "alternate") == "alternate"), None)
            yield (entry.findtext(ATOM + "id"), entry.findtext(ATOM + "title"), link,
                   entry.findtext(ATOM + "published") or entry.findtext(ATOM + "updated"))
    elif root.tag == "rss" and root.find("channel") is not None:
        for item in root.iterfind("channel/item"):
            yield (item.findtext("guid"), item.findtext("title"), item.findtext("link"),
                   item.findtext("pubDate") or item.findtext(DC + "date"))
    else:
        raise ValueError("Choose an RSS 2.0 or Atom feed.")


def _json(raw):
    try:
        feed = json.loads(raw)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("Invalid JSON Feed document.") from None
    if (not isinstance(feed, dict) or feed.get("version") not in
            ("https://jsonfeed.org/version/1", "https://jsonfeed.org/version/1.1")
            or not isinstance(feed.get("items"), list)):
        raise ValueError("Choose a JSON Feed version 1 or 1.1 document.")
    for item in feed["items"]:
        if isinstance(item, dict):
            yield (item.get("id"), item.get("title"), item.get("url") or item.get("external_url"),
                   item.get("date_published") or item.get("date_modified"))
        else:
            yield None, None, None, None


def _published(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 100:
        return None
    try:
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            stamp = parsedate_to_datetime(value)
        return stamp.astimezone(timezone.utc).timestamp() if stamp.tzinfo else None
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _link(base, raw):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 2048:
        return None
    try:
        link = urljoin(base, raw.strip())
        parts = urlsplit(link)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or parts.password is not None or any(ord(c) < 32 or c == "\\" for c in link)):
            return None
    except ValueError:
        return None
    return link


def read(raw, kind, url, *, now, max_age_hours, credential=None):
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ValueError("A feed must fit within 512 KiB.")
    if kind not in ("rss", "json"):
        raise ValueError("Choose RSS/Atom or JSON Feed.")
    rows = _xml(raw) if kind == "rss" else _json(raw)
    return normalize(rows, url, now=now, max_age_hours=max_age_hours, credential=credential)


def normalize(rows, url, *, now, max_age_hours, credential=None):
    entries, seen = [], set()
    skipped = {"invalid": 0, "stale": 0, "duplicate": 0}
    truncated = False
    for index, (key, title, raw_link, date) in enumerate(rows):
        if index >= MAX_ITEMS:
            truncated = True
            break
        link = _link(url, raw_link)
        key = key or link
        if (not isinstance(key, str) or not key.strip() or len(key) > 2048
                or not isinstance(title, str) or not title.strip()
                or (credential and any(credential in field for field in (key, title, link or "")))):
            skipped["invalid"] += 1
            continue
        published = _published(date)
        if (published is not None and published > now + 300) or (max_age_hours and published is None):
            skipped["invalid"] += 1
            continue
        if max_age_hours and now - published > max_age_hours * 3600:
            skipped["stale"] += 1
            continue
        try:
            digest = hashlib.sha256(key.strip().encode("utf-8")).hexdigest()
            title.encode("utf-8")
            if link:
                link.encode("utf-8")
        except UnicodeEncodeError:
            skipped["invalid"] += 1
            continue
        if digest in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(digest)
        entries.append({"key": digest, "title": " ".join(title.split())[:300], "url": link, "published_at": published})
    return entries, {"skipped": skipped, "truncated": truncated}
