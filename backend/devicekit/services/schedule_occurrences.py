"""Bind a timer delivery to one reviewed workflow run in the admission transaction."""
from dataclasses import dataclass
import time
import uuid

from devicekit.models import Automation, AutomationSchedule
from devicekit.services.activation import revision_hash


def interval_options(updates):
    if not isinstance(updates, dict) or updates.keys() - {"interval_minutes", "enabled", "device_id"}:
        raise ValueError("Choose a phone, interval or enabled state.")
    values = dict(updates)
    if "interval_minutes" in values:
        minutes = values["interval_minutes"]
        if isinstance(minutes, str) and minutes.isascii() and minutes.isdecimal() and len(minutes) <= 10:
            minutes = int(minutes)
        if type(minutes) is not int or not 1 <= minutes <= 2147483647:
            raise ValueError("Use a positive whole number of minutes.")
        values["interval_minutes"] = minutes
    if "enabled" in values and type(values["enabled"]) is not bool:
        raise ValueError("Use true or false for the schedule state.")
    if "device_id" in values and (not isinstance(values["device_id"], str)
                                 or not values["device_id"].strip() or len(values["device_id"]) > 200):
        raise ValueError("Select a valid phone for this interval.")
    return values


@dataclass(frozen=True)
class ScheduleOccurrence:
    revision: str
    planned_at: float
    interval_id: str | None = None
    configured_device: str | None = None
    cron_job_id: str | None = None
    calendar: dict | None = None

    def run_id(self, automation_id):
        # Scheduled job messages can be redelivered after the workflow was already queued.
        key = self.cron_job_id or f"{self.interval_id}/{self.planned_at!r}"
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"devicekit/schedule/{automation_id}/{key}"))

    def claim(self, session, automation):
        """The caller already holds the SQLite writer or the PostgreSQL admission lock."""
        row = session.query(Automation).filter_by(id=automation["id"]).with_for_update().one_or_none()
        if (row is None or not row.active_revision or revision_hash(row.active_revision) != self.revision
                or row.phone_assignment != automation.get("phone_assignment")):
            return False
        if self.interval_id is None:
            return True
        schedule = (session.query(AutomationSchedule).filter_by(id=self.interval_id, automation_id=row.id)
                    .with_for_update().one_or_none())
        now = time.time()
        if (not schedule or not schedule.enabled or schedule.next_run_at != self.planned_at
                or schedule.device_id != self.configured_device or self.planned_at > now):
            return False
        schedule.last_run_at = now
        schedule.next_run_at = now + max(1, schedule.interval_minutes) * 60
        return True
