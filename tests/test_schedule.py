from datetime import datetime, time, timezone

from app.schedule import next_fire_at

UTC = timezone.utc


def test_basic_ist_to_utc():
    # due 5th, 2 days before, 09:00 IST -> 3rd 03:30 UTC
    f, cycle = next_fire_at(5, 2, time(9, 0), "Asia/Kolkata", datetime(2026, 12, 1, tzinfo=UTC))
    assert f == datetime(2026, 12, 3, 3, 30, tzinfo=UTC)
    assert cycle.isoformat() == "2026-12-05"


def test_feb_clamp_non_leap():
    f, cycle = next_fire_at(31, 0, time(9, 0), "UTC", datetime(2027, 2, 1, tzinfo=UTC))
    assert cycle.isoformat() == "2027-02-28"
    assert f == datetime(2027, 2, 28, 9, 0, tzinfo=UTC)


def test_feb_clamp_leap_year():
    _, cycle = next_fire_at(31, 0, time(9, 0), "UTC", datetime(2028, 2, 1, tzinfo=UTC))
    assert cycle.isoformat() == "2028-02-29"


def test_lead_time_crosses_month_boundary():
    # due Mar 2, 5 days before -> fires Feb 25, found while "now" is in February
    f, cycle = next_fire_at(2, 5, time(9, 0), "UTC", datetime(2027, 2, 10, tzinfo=UTC))
    assert f == datetime(2027, 2, 25, 9, 0, tzinfo=UTC)
    assert cycle.isoformat() == "2027-03-02"


def test_already_past_rolls_to_next_month():
    f, cycle = next_fire_at(5, 0, time(9, 0), "UTC", datetime(2026, 12, 6, tzinfo=UTC))
    assert f == datetime(2027, 1, 5, 9, 0, tzinfo=UTC)
    assert cycle.isoformat() == "2027-01-05"


def test_strictly_after():
    now = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    f, _ = next_fire_at(5, 0, time(9, 0), "UTC", now)
    assert f > now


def test_year_rollover():
    f, cycle = next_fire_at(1, 0, time(9, 0), "UTC", datetime(2026, 12, 15, tzinfo=UTC))
    assert cycle.isoformat() == "2027-01-01"
