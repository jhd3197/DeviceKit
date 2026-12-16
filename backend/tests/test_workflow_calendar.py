from datetime import datetime, timedelta, timezone

import pytest

from devicekit.jobs.models import _epoch
from devicekit.services.workflow_calendar import WorkflowCalendar, start_outcome


def calendar(expression, **rules):
    return WorkflowCalendar.parse({"expression": expression, "timezone": "America/New_York", **rules})


def test_dst_gap_and_fold_with_single_occurrence():
    spring = calendar("30 2 * * *")
    assert spring.next_utc(datetime(2026, 3, 7, 8)) == datetime(2026, 3, 9, 6, 30)
    fall = calendar("30 1 * * *")
    assert fall.next_utc(datetime(2026, 11, 1, 4)) == datetime(2026, 11, 1, 5, 30)
    for start in (datetime(2026, 11, 1, 5, 30), datetime(2026, 11, 1, 6, 15)):
        assert fall.next_utc(start) == datetime(2026, 11, 2, 6, 30)


def test_weekdays_quiet_hours_and_excluded_date_share_one_preview():
    rule = calendar("* * * * *", weekdays="Mon,Fri", skip_dates="2026-12-14",
                    quiet_start="22:00", quiet_end="08:00")
    start = datetime(2026, 12, 12, 2, 59)  # Friday 21:59
    assert rule.next_utc(start) == datetime(2026, 12, 18, 13)
    preview = rule.preview(start, 2)
    assert preview[0]["local"] == "2026-12-18T08:00:00-05:00"
    assert preview[1]["utc"] == "2026-12-18T13:01:00+00:00"
    assert WorkflowCalendar.parse(rule.config()) == rule


def test_same_day_quiet_period_and_latest_start():
    rule = calendar("* * * * *", quiet_start="12:00", quiet_end="13:00", max_lateness_minutes=10)
    start = datetime(2026, 12, 14, 16, 59, tzinfo=timezone.utc)
    assert rule.next_utc(start) == datetime(2026, 12, 14, 18)
    trigger = {"calendar": rule.config(), "planned_at": start.timestamp()}
    assert start_outcome(trigger, start.timestamp()) is None
    assert start_outcome(trigger, (start + timedelta(minutes=2)).timestamp())["code"] == "schedule_closed"
    assert start_outcome(trigger, (start + timedelta(hours=3)).timestamp())["code"] == "schedule_late"


@pytest.mark.parametrize("extra", [
    {"timezone":"Local"}, {"quiet_start":"24:00"}, {"quiet_start":"00:00", "quiet_end":"00:00"},
    {"weekdays":"Fri,Monday"}, {"skip_dates":"2026-02-30"}, {"overlap":"parallel"},
    {"max_lateness_minutes":False}, {"max_lateness_minutes":0}, {"expression":"R * * * *"},
])
def test_invalid_calendar_is_rejected(extra):
    with pytest.raises(ValueError):
        WorkflowCalendar.parse({"expression":"* * * * *", **extra})


def test_default_utc_clock_is_independent_of_host_timezone():
    rule = WorkflowCalendar.parse({"expression":"30 8 * * *"})
    assert rule.preview(datetime(2026, 12, 14, 8))[0]["local"] == "2026-12-14T08:30:00+00:00"
    assert _epoch(datetime(1970, 1, 2)) == 86400
