"""Pure schedule math: when should the next reminder fire? No I/O, easy to test."""
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


def due_date_for(year: int, month: int, due_day: int) -> date:
    # due_day=31 in Feb clamps to the last real day of that month
    return date(year, month, min(due_day, monthrange(year, month)[1]))


def cycle_for(year: int, month: int, due_day: int) -> date:
    """A cycle is identified by its due date (used for idempotent notifications)."""
    return due_date_for(year, month, due_day)


def fire_at(year: int, month: int, due_day: int, days_before: int,
            remind_time: time, tz: str) -> datetime:
    zone = ZoneInfo(tz)
    fire_date = due_date_for(year, month, due_day) - timedelta(days=days_before)
    return datetime.combine(fire_date, remind_time, tzinfo=zone).astimezone(timezone.utc)


def next_fire_at(due_day: int, days_before: int, remind_time: time, tz: str,
                 after: datetime) -> tuple[datetime, date]:
    """First fire time strictly after `after` (UTC-aware), plus the cycle it belongs to."""
    y, m = after.year, after.month
    # lead time can pull a fire into the previous month, so start one month back
    m -= 1
    if m == 0:
        y, m = y - 1, 12
    for _ in range(3):
        f = fire_at(y, m, due_day, days_before, remind_time, tz)
        if f > after:
            return f, cycle_for(y, m, due_day)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    raise AssertionError("unreachable: a fire time always exists within 3 months")
