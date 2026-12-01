from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .db import DBConnection

ROOM_FACT_TYPES = ["llm_room_digest", "llm_room_thermal"]


@dataclass(frozen=True, slots=True)
class AnomalyInsight:
    time: datetime
    description: str | None
    fact_count: int | None


@dataclass(frozen=True, slots=True)
class MlAnomaly:
    fact_type: str
    time: datetime
    description: str | None
    device_id: int | None
    device_name: str | None
    room_name: str | None
    score: float | None
    occurrences: int = 1  # how many times this (kind, device) fired in the window


@dataclass(frozen=True, slots=True)
class BatteryInsight:
    time: datetime
    description: str | None
    device_count: int | None
    low_count: int | None


@dataclass(frozen=True, slots=True)
class BatteryStatus:
    device_id: int
    device_name: str | None
    room_name: str | None
    avg_level: float | None
    daily_drain: float | None
    days_remaining: float | None = None
    replace_by: date | None = None


@dataclass(frozen=True, slots=True)
class RoomNarrative:
    fact_type: str
    room_name: str
    time: datetime
    description: str | None


@dataclass(frozen=True, slots=True)
class EventCount:
    fact_type: str
    n: int


@dataclass(frozen=True, slots=True)
class ApplianceEnergy:
    device_id: int
    device_name: str | None
    room_name: str | None
    kwh_cur: float
    kwh_prev: float
    # Current-month hour accounting. "reported" = the plug sent at least one reading;
    # "carried" = no reading, so the last known wattage was carried forward (normal —
    # ingestion is on-change-only); "unknown" = nothing reported for longer than the
    # carry cap, so the plug was probably offline and those hours are not counted.
    hours_reported: int
    hours_carried: int
    hours_unknown: int
    # Previous-month accounting, kept only to decide whether the comparison is fair.
    hours_known_prev: int
    hours_unknown_prev: int

    @property
    def delta_kwh(self) -> float:
        return self.kwh_cur - self.kwh_prev

    @property
    def prev_incomplete(self) -> bool:
        """True when too much of the previous month is missing to compare against.

        This is not hypothetical: plug_energy_hourly can only be backfilled from raw
        `sensor_readings`, which are dropped at 30 days — so the month before the
        aggregate was created is partial, and a naive delta reads as a huge jump in
        consumption that never happened.
        """
        total = self.hours_known_prev + self.hours_unknown_prev
        return not total or self.hours_unknown_prev / total > 0.1

    @property
    def delta_pct(self) -> float | None:
        """None when there is nothing fair to compare against — rendered as "new"/"n/a"."""
        if self.prev_incomplete or not self.kwh_prev:
            return None
        return 100.0 * (self.kwh_cur - self.kwh_prev) / self.kwh_prev

    @property
    def has_gap(self) -> bool:
        """True when enough hours went unattributed that the total is an under-count."""
        total = self.hours_reported + self.hours_carried + self.hours_unknown
        return bool(total) and self.hours_unknown / total > 0.02


@dataclass(frozen=True, slots=True)
class MonthTotal:
    month_local: datetime
    kwh: float


async def fetch_anomaly_insights(
    conn: DBConnection, start: datetime, end: datetime
) -> list[AnomalyInsight]:
    rows = await conn.fetch(
        """
        SELECT time,
               description,
               (metadata->>'fact_count')::int AS fact_count
        FROM facts
        WHERE fact_type = 'llm_anomaly_insight'
          AND time >= $1 AND time < $2
        ORDER BY time DESC
        """,
        start,
        end,
    )
    return [AnomalyInsight(**dict(r)) for r in rows]


async def fetch_ml_anomalies(
    conn: DBConnection, start: datetime, end: datetime, limit: int
) -> list[MlAnomaly]:
    # One row per (kind, device), not per fact. ml-analyst re-writes the same
    # detection on every run, so a persistent anomaly produces a dozen identical
    # rows in a day — which would fill the table and push every other device out
    # under `limit`. Keep the worst score and count the repeats instead.
    #
    # score is IsolationForest.decision_function (ml-analyst/src/inference.py) —
    # MORE NEGATIVE IS MORE ANOMALOUS, so ASC is worst-first. Do not "fix" to DESC.
    rows = await conn.fetch(
        r"""
        SELECT * FROM (
            SELECT DISTINCT ON (f.fact_type, f.device_id)
                   f.fact_type,
                   f.time,
                   f.description,
                   f.device_id,
                   COALESCE(d.device_name, 'device ' || f.device_id::text) AS device_name,
                   d.room_name,
                   (f.metadata->>'score')::float8 AS score,
                   COUNT(*) OVER (PARTITION BY f.fact_type, f.device_id)::int AS occurrences
            FROM facts f
            LEFT JOIN devices d ON d.device_id = f.device_id
            WHERE f.fact_type LIKE 'ml\_anomaly\_%'
              AND f.time >= $1 AND f.time < $2
            ORDER BY f.fact_type, f.device_id, (f.metadata->>'score')::float8 ASC
        ) w
        ORDER BY score ASC NULLS LAST, time DESC
        LIMIT $3
        """,
        start,
        end,
        limit,
    )
    return [MlAnomaly(**dict(r)) for r in rows]


async def fetch_battery_insight(
    conn: DBConnection, start: datetime, end: datetime
) -> BatteryInsight | None:
    row = await conn.fetchrow(
        """
        SELECT time,
               description,
               (metadata->>'device_count')::int AS device_count,
               (metadata->>'low_count')::int    AS low_count
        FROM facts
        WHERE fact_type = 'llm_battery_insight'
          AND time >= $1 AND time < $2
        ORDER BY time DESC
        LIMIT 1
        """,
        start,
        end,
    )
    return BatteryInsight(**dict(row)) if row else None


async def fetch_battery_status(conn: DBConnection, days: int = 2) -> list[BatteryStatus]:
    # Same source llm-analyst uses for its battery prompt — ml-analyst's daily
    # ml_forecast_battery facts — so the email's numbers and the narrative cannot disagree.
    # Nothing is derived here: the old `avg_level / AVG(daily_drain > 0)` overstated drain
    # several times, because daily_drain is a within-day range over a once-a-day poll.
    rows = await conn.fetch(
        """
        SELECT DISTINCT ON (f.device_id)
               f.device_id,
               d.device_name,
               d.room_name,
               (f.metadata->>'level')::float          AS avg_level,
               (f.metadata->>'drain_per_day')::float  AS daily_drain,
               (f.metadata->>'days_remaining')::float AS days_remaining,
               (f.metadata->>'replace_by')::date      AS replace_by
        FROM facts f
        JOIN devices d ON d.device_id = f.device_id
        WHERE f.fact_type = 'ml_forecast_battery'
          AND f.time >= NOW() - MAKE_INTERVAL(days => $1)
          AND f.metadata->>'replace_by' IS NOT NULL
        ORDER BY f.device_id, f.time DESC
        """,
        days,
    )
    return sorted(
        (BatteryStatus(**dict(r)) for r in rows),
        key=lambda b: (b.days_remaining is None, b.days_remaining),
    )


async def fetch_room_narratives(
    conn: DBConnection, start: datetime, end: datetime
) -> list[RoomNarrative]:
    # DISTINCT ON keeps the newest per (type, room): if llm-analyst ran twice in the
    # window — a catch-up after a restart — the email must not show both.
    rows = await conn.fetch(
        """
        SELECT DISTINCT ON (fact_type, metadata->>'room_name')
               fact_type,
               metadata->>'room_name' AS room_name,
               time,
               description
        FROM facts
        WHERE fact_type = ANY($3::text[])
          AND time >= $1 AND time < $2
          AND metadata->>'room_name' IS NOT NULL
        ORDER BY fact_type, metadata->>'room_name', time DESC
        """,
        start,
        end,
        ROOM_FACT_TYPES,
    )
    return [RoomNarrative(**dict(r)) for r in rows]


async def fetch_event_counts(
    conn: DBConnection, start: datetime, end: datetime
) -> list[EventCount]:
    rows = await conn.fetch(
        r"""
        SELECT fact_type, COUNT(*) AS n
        FROM facts
        WHERE time >= $1 AND time < $2
          AND fact_type NOT LIKE 'llm\_%'
        GROUP BY fact_type
        ORDER BY n DESC
        """,
        start,
        end,
    )
    return [EventCount(fact_type=r["fact_type"], n=int(r["n"])) for r in rows]


# Plug readings are ingested ON CHANGE ONLY, so an hour with no row means "power
# unchanged since the last reading" — not zero, and not missing. The correct energy
# for such an hour is the last reported wattage carried forward (LOCF), which is why
# plug_energy_hourly carries `last_power` at all.
#
# The carry is capped: past this many hours of total silence the plug is assumed
# offline rather than idle, and those hours are counted as unknown instead of
# accruing phantom energy. Without the cap, a plug removed from the circuit (device
# 210, 2026-08-30) would keep "consuming" its last wattage forever.
CARRY_FORWARD_CAP_HOURS = 24

# Shared by the appliance and trend queries: gapfill every hour in the range, then
# decide each hour's wattage — measured, carried, or unknown.
_HOURLY_WATTS_CTE = f"""
    WITH gf AS (
        SELECT time_bucket_gapfill('1 hour', hour) AS h,
               device_id,
               avg(avg_power)               AS avg_w,
               locf(last(last_power, hour)) AS carried_w,
               locf(last(hour, hour))       AS last_seen
        FROM plug_energy_hourly
        WHERE hour >= {{lo}} AND hour < {{hi}}
          {{device_filter}}
        GROUP BY h, device_id
    ), w AS (
        SELECT h,
               device_id,
               CASE
                   WHEN avg_w IS NOT NULL THEN avg_w
                   WHEN last_seen IS NOT NULL
                        AND h - last_seen <= INTERVAL '{CARRY_FORWARD_CAP_HOURS} hours'
                        THEN carried_w
               END AS watts,
               (avg_w IS NULL) AS carried
        FROM gf
    )
"""


async def fetch_appliance_energy(
    conn: DBConnection,
    cur_start: datetime,
    cur_end: datetime,
    prev_start: datetime,
    device_ids: list[int] | None,
) -> list[ApplianceEnergy]:
    """Per-plug kWh for two consecutive months, gap-aware, in one scan.

    The name and room come from `devices`, never from the aggregate: a continuous
    aggregate snapshots them per bucket, so a renamed device would otherwise split
    into two rows for the same appliance (devices 189 and 210 each carry two names).

    The AMP/VOLT meter children on adjacent device ids never appear —
    plug_energy_hourly itself filters device_type = 'PLUG'.
    """
    sql = _HOURLY_WATTS_CTE.format(
        lo="$3",
        hi="$2",
        device_filter="AND ($4::int[] IS NULL OR device_id = ANY($4::int[]))",
    ) + """
        SELECT w.device_id,
               d.device_name,
               d.room_name,
               (COALESCE(SUM(w.watts) FILTER (WHERE w.h >= $1), 0) / 1000.0)::float8 AS kwh_cur,
               (COALESCE(SUM(w.watts) FILTER (WHERE w.h <  $1), 0) / 1000.0)::float8 AS kwh_prev,
               COUNT(*) FILTER (WHERE w.h >= $1 AND NOT w.carried)::int                     AS hours_reported,
               COUNT(*) FILTER (WHERE w.h >= $1 AND w.carried AND w.watts IS NOT NULL)::int AS hours_carried,
               COUNT(*) FILTER (WHERE w.h >= $1 AND w.watts IS NULL)::int                   AS hours_unknown,
               COUNT(*) FILTER (WHERE w.h <  $1 AND w.watts IS NOT NULL)::int               AS hours_known_prev,
               COUNT(*) FILTER (WHERE w.h <  $1 AND w.watts IS NULL)::int                   AS hours_unknown_prev
        FROM w
        JOIN devices d ON d.device_id = w.device_id
        GROUP BY w.device_id, d.device_name, d.room_name
        ORDER BY kwh_cur DESC
    """
    rows = await conn.fetch(sql, cur_start, cur_end, prev_start, device_ids or None)
    return [ApplianceEnergy(**dict(r)) for r in rows]


async def fetch_monthly_trend(
    conn: DBConnection, start: datetime, end: datetime, tz_name: str
) -> list[MonthTotal]:
    """Whole-house metered total per calendar month, same gap-aware method.

    Months where more than 10% of device-hours are unknown are dropped rather than
    plotted low — a partial month at the start of history would otherwise read as a
    real drop in consumption.
    """
    sql = _HOURLY_WATTS_CTE.format(lo="$1", hi="$2", device_filter="") + """
        , m AS (
            SELECT date_trunc('month', h AT TIME ZONE $3) AS month_local,
                   SUM(watts)                             AS watt_hours,
                   COUNT(*)                               AS hours_total,
                   COUNT(*) FILTER (WHERE watts IS NULL)  AS hours_unknown
            FROM w
            GROUP BY 1
        )
        SELECT month_local, (watt_hours / 1000.0)::float8 AS kwh
        FROM m
        WHERE watt_hours IS NOT NULL
          AND hours_unknown::float8 / NULLIF(hours_total, 0) < 0.1
        ORDER BY month_local
    """
    rows = await conn.fetch(sql, start, end, tz_name)
    return [MonthTotal(month_local=r["month_local"], kwh=float(r["kwh"] or 0.0)) for r in rows]
