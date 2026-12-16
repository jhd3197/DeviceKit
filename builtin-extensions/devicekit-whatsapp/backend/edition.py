"""Evaluate a dated edition against its publication day in the configured time zone."""
from datetime import datetime, timedelta


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Missing timestamp.")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("The timestamp has no time zone.")
    return stamp


def assess(feed, post, now, require_date=False):
    day = now.date()
    report = {"key": post["key"], "expected_day": day.isoformat(), "source_day": None}

    def verdict(state, message):
        return {**report, "state": state, "message": message}

    if type(post.get("available")) is not bool:
        return verdict("invalid_edition", "The feed has no valid availability flag.")
    generated = feed.get("generated_at")
    source = post.get("data_at")
    try:
        if generated is not None:
            created = _timestamp(generated)
            if created > now + timedelta(minutes=5):
                return verdict("invalid_edition", "The feed generation time is in the future.")
            if created.astimezone(now.tzinfo).date() != day:
                return verdict("stale_edition", "The feed was generated on a different publication day.")
        if not post["available"]:
            if require_date and generated is None:
                return verdict("undated_edition", "The feed has no date for its availability report.")
            return verdict("post_unavailable", str(post.get("reason") or "The feed has no edition today.")[:300])
        if not isinstance(post.get("text"), str) or not post["text"].strip():
            return verdict("invalid_edition", "The feed marks the edition available but its text is empty.")
        if source is None:
            if require_date or generated is not None:
                return verdict("undated_edition", "The feed has no source timestamp for this edition.")
            return verdict("undated", "The source does not supply edition dates.")
        stamp = _timestamp(source)
        source_day = stamp.astimezone(now.tzinfo).date()
        report["source_day"] = source_day.isoformat()
        if stamp > now + timedelta(minutes=5):
            return verdict("invalid_edition", "The edition source timestamp is in the future.")
        if source_day != day:
            return verdict("stale_edition", f"The source edition is dated {source_day}. Expected {day}.")
        return verdict("current", "The source edition matches the publication day.")
    except (ValueError, OverflowError):
        return verdict("invalid_edition", "The feed contains an invalid or unzoned timestamp.")
