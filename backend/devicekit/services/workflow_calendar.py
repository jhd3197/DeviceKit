"""A workflow cron uses local wall time. Stored scheduler deadlines stay naive UTC."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import re

from croniter import croniter, CroniterBadDateError
import pytz

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
UTC = timezone.utc


def _entries(value, label, limit):
    if value is None or value == "":
        return ()
    if isinstance(value, str) and len(value) <= limit * 16:
        value = [part.strip() for part in value.split(",")]
    if not isinstance(value, (tuple, list)) or len(value) > limit or any(
            not isinstance(part, str) or not part for part in value):
        raise ValueError(f"Use up to {limit} comma-separated {label}.")
    return tuple(dict.fromkeys(value))


def _clock(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError("Enter quiet hours as HH:MM in local time.")
    return time.fromisoformat(value)


@dataclass(frozen=True)
class WorkflowCalendar:
    expression: str
    zone: object
    weekdays: tuple
    excluded: tuple
    quiet_start: time | None
    quiet_end: time | None
    max_lateness_minutes: int | None
    overlap: str

    @classmethod
    def parse(cls, config):
        expression = config.get("expression")
        if (not isinstance(expression, str) or len(expression) > 120 or len(expression.split()) != 5
                or re.search(r"(?:^|[ ,])(?:R|H)(?:$|[ /(,])", expression, re.I)
                or not croniter.is_valid(expression)):
            raise ValueError("Use a deterministic five-field cron expression.")
        name = config.get("timezone") or "UTC"
        if not isinstance(name, str) or name not in pytz.all_timezones_set:
            raise ValueError("Choose an IANA time zone such as America/New_York or UTC.")
        weekdays = tuple(w.lower() for w in _entries(config.get("weekdays"), "weekdays", 7))
        if any(w not in WEEKDAYS for w in weekdays):
            raise ValueError("Use weekday names Mon, Tue, Wed, Thu, Fri, Sat or Sun.")
        excluded = _entries(config.get("skip_dates"), "excluded dates", 100)
        try:
            if any(date.fromisoformat(v).isoformat() != v for v in excluded):
                raise ValueError
        except ValueError:
            raise ValueError("Use YYYY-MM-DD for each excluded local date.") from None
        start, end = _clock(config.get("quiet_start")), _clock(config.get("quiet_end"))
        if (start is None) != (end is None) or (start is not None and start == end):
            raise ValueError("Choose a start and a different end for quiet hours.")
        late = config.get("max_lateness_minutes")
        if late in (None, ""):
            late = None
        elif isinstance(late, bool) or not re.fullmatch(r"[0-9]{1,5}", str(late)) or not 1 <= int(late) <= 10080:
            raise ValueError("Maximum lateness must be between 1 and 10080 minutes.")
        else:
            late = int(late)
        overlap = config.get("overlap") or "allow"
        if overlap not in ("allow", "skip"):
            raise ValueError("Choose allow or skip for overlapping runs.")
        return cls(expression, pytz.timezone(name), weekdays, excluded, start, end, late, overlap)

    def config(self):
        return {"expression": self.expression, "timezone": self.zone.zone, "weekdays": list(self.weekdays),
                "skip_dates": list(self.excluded), "quiet_start": self.quiet_start.strftime("%H:%M") if self.quiet_start else None,
                "quiet_end": self.quiet_end.strftime("%H:%M") if self.quiet_end else None,
                "max_lateness_minutes": self.max_lateness_minutes, "overlap": self.overlap}

    def opens_after(self, local):
        """If closed, return the earliest local wall time worth considering again."""
        day = local.date()
        if (self.weekdays and WEEKDAYS[day.weekday()] not in self.weekdays) or day.isoformat() in self.excluded:
            return datetime.combine(day + timedelta(days=1), time.min)
        start, end = self.quiet_start, self.quiet_end
        if start is None:
            return None
        clock = local.time()
        if start < end and start <= clock < end:
            return datetime.combine(day, end)
        if start > end and (clock >= start or clock < end):
            return datetime.combine(day + timedelta(days=int(clock >= start)), end)
        return None

    def next_utc(self, base):
        base = base.replace(tzinfo=UTC) if base.tzinfo is None else base.astimezone(UTC)
        wall = base.astimezone(self.zone).replace(tzinfo=None)
        iterator = croniter(self.expression, wall, max_years_between_matches=8)
        for _ in range(4096):
            try:
                candidate = iterator.get_next(datetime)
            except CroniterBadDateError:
                break
            if candidate > wall + timedelta(days=366 * 8):
                break
            opens = self.opens_after(candidate)
            if opens is not None:
                iterator.set_current(opens - timedelta(seconds=1), force=True)
                continue
            try:
                instant = self.zone.localize(candidate, is_dst=None)
            except pytz.NonExistentTimeError:
                continue
            except pytz.AmbiguousTimeError:
                # Use the first occurrence even in zones with negative daylight saving.
                instant = min(self.zone.localize(candidate, is_dst=flag) for flag in (True, False))
            if instant > base:
                return instant.astimezone(UTC).replace(tzinfo=None)
        raise ValueError("No permitted occurrence found within eight years. Review the cron and calendar.")

    def preview(self, base, count=5):
        result = []
        for _ in range(count):
            base = self.next_utc(base)
            instant = base.replace(tzinfo=UTC)
            result.append({"utc": instant.isoformat(), "local": instant.astimezone(self.zone).isoformat()})
        return result


def start_outcome(trigger, now):
    """A timer may wait in either queue. Check the actual start against its reviewed calendar."""
    config = trigger.get("calendar")
    if not config:
        return None
    calendar = WorkflowCalendar.parse(config)
    if (calendar.max_lateness_minutes is not None
            and now - trigger["planned_at"] > calendar.max_lateness_minutes * 60):
        return {"code": "schedule_late", "message": "The allowed start delay has passed."}
    if calendar.opens_after(datetime.fromtimestamp(now, calendar.zone).replace(tzinfo=None)):
        return {"code": "schedule_closed", "message": "The local calendar is closed for new runs."}
    return None
