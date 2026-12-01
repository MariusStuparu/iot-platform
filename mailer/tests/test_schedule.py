from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from src.schedule import (
    DAILY,
    MONTHLY,
    _seconds_until,
    daily_window,
    due_reports,
    local_month_bounds,
    previous_month,
)

TZ = ZoneInfo("Europe/Bucharest")


def _due(now, **overrides):
    kwargs = dict(
        daily_hour=10,  # local; September is UTC+3, so 07:00 UTC
        daily_minute=0,
        monthly_hour=10,
        monthly_minute=30,
        monthly_day=1,
        tz=TZ,
        max_catchup_hours=12,
    )
    kwargs.update(overrides)
    return due_reports(now, **kwargs)


def test_seconds_until_later_today():
    now = datetime(2026, 9, 24, 3, 0, 0, tzinfo=timezone.utc)
    assert _seconds_until(7, 0, now=now) == 4 * 3600


def test_seconds_until_rolls_to_tomorrow_when_past():
    now = datetime(2026, 9, 24, 9, 0, 0, tzinfo=timezone.utc)
    assert _seconds_until(7, 0, now=now) == 22 * 3600


def test_previous_month_crosses_year_boundary():
    assert previous_month(date(2026, 1, 15)) == date(2025, 12, 1)
    assert previous_month(date(2026, 9, 1)) == date(2026, 8, 1)


def _hours(month_start):
    start, end = local_month_bounds(month_start, TZ)
    return int((end - start) / timedelta(hours=1))


def test_month_bounds_handle_dst():
    # Bucharest springs forward in March and falls back in October.
    assert _hours(date(2026, 3, 1)) == 743
    assert _hours(date(2026, 10, 1)) == 745
    assert _hours(date(2026, 6, 1)) == 720


def test_month_bounds_are_utc_instants():
    start, end = local_month_bounds(date(2026, 9, 1), TZ)
    assert start.tzinfo is timezone.utc
    # September is UTC+3 locally, so the month opens at 21:00 UTC the previous day.
    assert start == datetime(2026, 8, 31, 21, 0, tzinfo=timezone.utc)
    assert end == datetime(2026, 9, 30, 21, 0, tzinfo=timezone.utc)


def test_daily_window_is_24h_ending_at_send_time():
    run_at = datetime(2026, 9, 24, 7, 0, tzinfo=timezone.utc)
    start, end = daily_window(run_at)
    assert end == run_at
    assert start == datetime(2026, 9, 23, 7, 0, tzinfo=timezone.utc)


def test_daily_not_due_a_second_before():
    assert _due(datetime(2026, 9, 24, 6, 59, 59, tzinfo=timezone.utc)) == []


def test_daily_due_just_after():
    reports = _due(datetime(2026, 9, 24, 7, 0, 1, tzinfo=timezone.utc))
    assert [r.report_type for r in reports] == [DAILY]
    assert reports[0].period_key == "2026-09-24"


def test_first_of_month_yields_both_and_covers_previous_month():
    reports = _due(datetime(2026, 9, 1, 7, 31, tzinfo=timezone.utc))
    assert {r.report_type for r in reports} == {DAILY, MONTHLY}
    monthly = next(r for r in reports if r.report_type == MONTHLY)
    assert monthly.period_key == "2026-08"


def test_monthly_not_due_before_its_minute():
    reports = _due(datetime(2026, 9, 1, 7, 29, tzinfo=timezone.utc))
    assert [r.report_type for r in reports] == [DAILY]


def test_stale_report_is_not_due():
    # 20 hours past the 07:00 daily, with a 12 hour catch-up bound.
    now = datetime(2026, 9, 25, 3, 0, tzinfo=timezone.utc)
    assert _due(now, max_catchup_hours=12) == []


def test_within_catchup_window_is_still_due():
    now = datetime(2026, 9, 24, 15, 0, tzinfo=timezone.utc)
    assert [r.report_type for r in _due(now)] == [DAILY]


def test_monthly_day_other_than_first():
    reports = _due(datetime(2026, 9, 3, 7, 31, tzinfo=timezone.utc), monthly_day=3)
    monthly = next(r for r in reports if r.report_type == MONTHLY)
    assert monthly.period_key == "2026-08"


# --- local-time scheduling across DST (the email arrived at 09:00 after fall-back) ---


def test_daily_due_at_10_local_in_winter_is_08_utc():
    # 2026-11-03 is EET (UTC+2): 10:00 local == 08:00 UTC.
    assert _due(datetime(2026, 11, 3, 7, 0, 1, tzinfo=timezone.utc)) == []
    reports = _due(datetime(2026, 11, 3, 8, 0, 1, tzinfo=timezone.utc))
    assert [r.report_type for r in reports] == [DAILY]
    assert reports[0].due_at == datetime(2026, 11, 3, 8, 0, tzinfo=timezone.utc)
    assert reports[0].period_key == "2026-11-03"


def test_daily_due_on_fall_back_day():
    # Bucharest falls back at 04:00 local on 2026-10-25; 10:00 that day is EET.
    reports = _due(datetime(2026, 10, 25, 8, 0, 1, tzinfo=timezone.utc))
    assert reports[0].due_at == datetime(2026, 10, 25, 8, 0, tzinfo=timezone.utc)


def test_monthly_due_at_local_time_in_winter():
    reports = _due(datetime(2026, 12, 1, 8, 30, 1, tzinfo=timezone.utc))
    monthly = next(r for r in reports if r.report_type == MONTHLY)
    assert monthly.due_at == datetime(2026, 12, 1, 8, 30, tzinfo=timezone.utc)
    assert monthly.period_key == "2026-11"


def test_seconds_until_local_hour_in_winter():
    now = datetime(2026, 11, 3, 6, 0, tzinfo=timezone.utc)  # 08:00 EET
    assert _seconds_until(10, 0, now=now, tz=TZ) == 2 * 3600


def test_seconds_until_spans_fall_back_night():
    # 10:00 EEST on 10-24 (07:00 UTC) -> next 10:00 is EET on 10-25 (08:00 UTC): 25h.
    now = datetime(2026, 10, 24, 7, 0, 1, tzinfo=timezone.utc)
    assert _seconds_until(10, 0, now=now, tz=TZ) == 25 * 3600 - 1


def test_seconds_until_spans_spring_forward_night():
    # 2027-03-28 springs forward: 10:00 EET (08:00 UTC) -> 10:00 EEST (07:00 UTC): 23h.
    now = datetime(2027, 3, 27, 8, 0, 1, tzinfo=timezone.utc)
    assert _seconds_until(10, 0, now=now, tz=TZ) == 23 * 3600 - 1
