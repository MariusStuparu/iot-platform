from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from .queries import (
    AnomalyInsight,
    ApplianceEnergy,
    BatteryInsight,
    BatteryStatus,
    EventCount,
    MlAnomaly,
    MonthTotal,
    RoomNarrative,
    fetch_anomaly_insights,
    fetch_appliance_energy,
    fetch_battery_insight,
    fetch_battery_status,
    fetch_event_counts,
    fetch_ml_anomalies,
    fetch_monthly_trend,
    fetch_room_narratives,
)
from .schedule import local_month_bounds, previous_month

if TYPE_CHECKING:
    from .db import DBConnection

# Months of history in the trend chart, including the one being reported.
TREND_MONTHS = 6


@dataclass(frozen=True, slots=True)
class DailyReport:
    day: date
    start: datetime
    end: datetime
    anomaly_insights: list[AnomalyInsight]
    ml_anomalies: list[MlAnomaly]
    battery_insight: BatteryInsight | None
    batteries: list[BatteryStatus]
    rooms: list[RoomNarrative]
    events: list[EventCount]


@dataclass(frozen=True, slots=True)
class MonthlyReport:
    month_start: date
    appliances: list[ApplianceEnergy]
    trend: list[MonthTotal]

    @property
    def total_kwh(self) -> float:
        return sum(a.kwh_cur for a in self.appliances)

    @property
    def prev_total_kwh(self) -> float:
        return sum(a.kwh_prev for a in self.appliances)

    @property
    def prev_incomplete(self) -> bool:
        """True when the previous month is too patchy for the headline comparison."""
        return any(a.prev_incomplete for a in self.appliances)

    @property
    def total_delta_pct(self) -> float | None:
        if self.prev_incomplete or not self.prev_total_kwh:
            return None
        return 100.0 * (self.total_kwh - self.prev_total_kwh) / self.prev_total_kwh

    @property
    def gapped(self) -> list[ApplianceEnergy]:
        """Appliances with enough unattributed hours that their total under-counts."""
        return [a for a in self.appliances if a.has_gap]


async def build_daily_report(
    conn: DBConnection, start: datetime, end: datetime, anomaly_limit: int
) -> DailyReport:
    return DailyReport(
        day=end.date(),
        start=start,
        end=end,
        anomaly_insights=await fetch_anomaly_insights(conn, start, end),
        ml_anomalies=await fetch_ml_anomalies(conn, start, end, anomaly_limit),
        battery_insight=await fetch_battery_insight(conn, start, end),
        batteries=await fetch_battery_status(conn),
        rooms=await fetch_room_narratives(conn, start, end),
        events=await fetch_event_counts(conn, start, end),
    )


async def build_monthly_report(
    conn: DBConnection,
    month_start: date,
    tz: ZoneInfo,
    device_ids: list[int] | None,
    now: datetime | None = None,
) -> MonthlyReport:
    cur_start, cur_end = local_month_bounds(month_start, tz)
    prev_start, _ = local_month_bounds(previous_month(month_start), tz)

    # The scheduled run always fires after the month has closed, but a manual preview
    # of the current month would otherwise count the hours that have not happened yet
    # as "unmeasured". Clamp so a preview reports on elapsed time only.
    now = now or datetime.now(timezone.utc)
    cur_end = min(cur_end, now)

    trend_from = month_start
    for _ in range(TREND_MONTHS - 1):
        trend_from = previous_month(trend_from)
    trend_start, _ = local_month_bounds(trend_from, tz)

    return MonthlyReport(
        month_start=month_start,
        appliances=await fetch_appliance_energy(conn, cur_start, cur_end, prev_start, device_ids),
        trend=await fetch_monthly_trend(conn, trend_start, cur_end, str(tz)),
    )


def month_from_period_key(period_key: str) -> date:
    """"2026-08" -> date(2026, 8, 1)."""
    year, month = period_key.split("-")
    return date(int(year), int(month), 1)


def day_from_period_key(period_key: str) -> date:
    return date.fromisoformat(period_key)


def month_label(month_start: date) -> str:
    return month_start.strftime("%B %Y")


def hours_in_month(start: datetime, end: datetime) -> int:
    return int((end - start) / timedelta(hours=1))
