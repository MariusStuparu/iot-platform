from datetime import datetime, timezone

from src.main import _seconds_until


def test_seconds_until_same_day_future_hour():
    now = datetime(2026, 6, 15, 3, 0, 0, tzinfo=timezone.utc)
    # next 04:00 is 1 hour away
    assert _seconds_until(4, 0, now=now) == 3600.0


def test_seconds_until_wraps_to_next_day():
    now = datetime(2026, 6, 15, 5, 30, 0, tzinfo=timezone.utc)
    # 04:00 already passed -> next day 04:00 = 22.5 hours
    assert _seconds_until(4, 0, now=now) == 22.5 * 3600


def test_seconds_until_respects_minute():
    now = datetime(2026, 6, 15, 4, 0, 0, tzinfo=timezone.utc)
    # next 04:15 is 15 minutes away
    assert _seconds_until(4, 15, now=now) == 900.0
