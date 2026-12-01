from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

DAILY = "daily"
MONTHLY = "monthly"


def _local_instant(day: date, hour: int, minute: int, tz: ZoneInfo) -> datetime:
    """UTC instant of wall-clock `hour:minute` on local `day` in `tz`.

    Converted to UTC before any arithmetic: Python compares and subtracts datetimes that
    share a tzinfo by wall clock, ignoring the offset, which is wrong across a DST change.
    """
    return datetime.combine(day, time(hour, minute), tzinfo=tz).astimezone(timezone.utc)


def _seconds_until(
    hour: int, minute: int = 0, now: datetime | None = None, tz: ZoneInfo | None = None
) -> float:
    """Seconds until the next local `hour:minute` in `tz` (UTC when omitted).

    Scheduling in local time keeps the send at the same wall-clock hour across DST; a
    fixed UTC hour drifts by one hour twice a year.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    zone = tz or ZoneInfo("UTC")
    local_today = now.astimezone(zone).date()
    target = _local_instant(local_today, hour, minute, zone)
    if target <= now:
        target = _local_instant(local_today + timedelta(days=1), hour, minute, zone)
    return (target - now).total_seconds()


def previous_month(day: date) -> date:
    """First day of the calendar month before the one `day` falls in."""
    first = day.replace(day=1)
    return (first - timedelta(days=1)).replace(day=1)


def local_month_bounds(month_start: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """UTC instants bounding a local calendar month, half-open [start, end).

    Bounds are computed here rather than with date_trunc(... AT TIME ZONE ...) in SQL:
    that form is not sargable and would force a full scan of a continuous aggregate
    with indefinite retention, and it cannot be unit-tested without a database.
    """
    first = month_start.replace(day=1)
    nxt = (first + timedelta(days=32)).replace(day=1)
    start = datetime(first.year, first.month, 1, tzinfo=tz).astimezone(timezone.utc)
    end = datetime(nxt.year, nxt.month, 1, tzinfo=tz).astimezone(timezone.utc)
    return start, end


def daily_window(run_at: datetime) -> tuple[datetime, datetime]:
    """The 24 hours ending at the send time.

    Deliberately not a calendar day: this is the window that contains the same
    morning's 04:00/05:00/06:00 UTC llm-analyst facts (the default 10:00
    local send is 07:00 UTC in summer, 08:00 UTC in winter) plus the preceding day's events.
    """
    return run_at - timedelta(hours=24), run_at


@dataclass(frozen=True, slots=True)
class DueReport:
    report_type: str  # daily | monthly
    period_key: str  # "2026-09-24" | "2026-08"
    due_at: datetime  # UTC instant it became due


def due_reports(
    now: datetime,
    *,
    daily_hour: int,
    daily_minute: int,
    monthly_hour: int,
    monthly_minute: int,
    monthly_day: int,
    tz: ZoneInfo,
    max_catchup_hours: int,
) -> list[DueReport]:
    """Reports whose send time has passed but is not yet stale.

    Hours and minutes are local wall-clock times in `tz`; `due_at` is the UTC instant.
    Pure function of the clock — the claim table decides whether one was already sent.
    """
    now = now.astimezone(timezone.utc)
    cutoff = timedelta(hours=max_catchup_hours)
    out: list[DueReport] = []
    local_today = now.astimezone(tz).date()

    daily_due = _local_instant(local_today, daily_hour, daily_minute, tz)
    if daily_due <= now <= daily_due + cutoff:
        out.append(DueReport(DAILY, local_today.isoformat(), daily_due))

    # The monthly report covers the last complete local month, so it is due on
    # `monthly_day` of the *current* local month.
    due_date = local_today.replace(day=1) + timedelta(days=monthly_day - 1)
    monthly_due = _local_instant(due_date, monthly_hour, monthly_minute, tz)
    if monthly_due <= now <= monthly_due + cutoff:
        covered = previous_month(local_today)
        out.append(DueReport(MONTHLY, f"{covered.year:04d}-{covered.month:02d}", monthly_due))

    return out
