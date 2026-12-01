from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, TypeAlias

import asyncpg
import pandas as pd
import structlog

from .config import settings
from .energy import HOURLY_COLUMNS

if TYPE_CHECKING:
    from asyncpg import Connection, Record
    from asyncpg.pool import PoolConnectionProxy

    # pool.acquire() hands out a PoolConnectionProxy, which forwards to a real
    # Connection at runtime but is not a subclass of one — so annotating these
    # helpers as Connection rejects every actual caller. Accept either, which is
    # the same union asyncpg's own type stubs use internally.
    DBConnection: TypeAlias = Connection[Record] | PoolConnectionProxy[Record]

logger = structlog.get_logger()

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            dsn=settings.postgres_dsn,
            min_size=1,
            max_size=3,
        )
        logger.info("database_pool_created")
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database_pool_closed")


async def insert_fact(
    conn: DBConnection,
    fact_type: str,
    description: str,
    metadata: dict,
    device_id: int | None = None,
) -> None:
    await conn.execute(
        """
        INSERT INTO facts (time, device_id, fact_type, description, metadata)
        VALUES ($1, $2, $3, $4, $5::jsonb)
        """,
        datetime.now(timezone.utc),
        device_id,
        fact_type,
        description,
        json.dumps(metadata),
    )


@dataclass(frozen=True, slots=True)
class ExteriorPoint:
    hour: datetime
    device_id: int
    device_name: str
    avg_value: float


async def fetch_recent_exterior(
    conn: DBConnection,
    hours: int = 1,
) -> list[ExteriorPoint]:
    rows = await conn.fetch(
        """
        SELECT hour, device_id, device_name, avg_value
        FROM exterior_sensors
        WHERE hour >= NOW() - MAKE_INTERVAL(hours => $1)
        ORDER BY device_id, hour
        """,
        hours,
    )
    return [ExteriorPoint(**dict(r)) for r in rows]


@dataclass(frozen=True, slots=True)
class BatteryLevelPoint:
    day: date
    device_id: int
    device_name: str
    room_name: str | None
    level: float


async def fetch_battery_levels(conn: DBConnection, days: int) -> list[BatteryLevelPoint]:
    """One averaged level per device per day, ascending — the series battery.py fits.

    `batteries_drain` has no retention policy, so it reaches back past the 30-day raw
    window. A device renamed mid-series appears under several names; callers key on id.
    """
    rows = await conn.fetch(
        """
        SELECT day::date AS day, device_id, device_name, room_name, avg_value AS level
        FROM batteries_drain
        WHERE day >= NOW() - MAKE_INTERVAL(days => $1)
          AND avg_value IS NOT NULL
        ORDER BY device_id, day
        """,
        days,
    )
    return [BatteryLevelPoint(**dict(r)) for r in rows]


async def fetch_issued_battery_forecasts(conn: DBConnection, issued_for: date) -> set[int]:
    """Devices that already have an ml_forecast_battery fact for `issued_for`."""
    rows = await conn.fetch(
        """
        SELECT device_id FROM facts
        WHERE fact_type = 'ml_forecast_battery'
          AND time >= $1::date - 1
          AND metadata->>'issued_for' = $2
        """,
        issued_for,
        issued_for.isoformat(),
    )
    return {r["device_id"] for r in rows}


@dataclass(frozen=True, slots=True)
class CurrentPoint:
    hour: datetime
    device_id: int
    device_name: str
    room_name: str
    avg_current: float


@dataclass(frozen=True, slots=True)
class VoltagePoint:
    hour: datetime
    device_id: int
    device_name: str
    room_name: str
    avg_voltage: float


async def fetch_recent_current(
    conn: DBConnection,
    hours: int = 1,
) -> list[CurrentPoint]:
    rows = await conn.fetch(
        """
        SELECT hour, device_id, device_name, room_name, avg_current
        FROM plug_current_hourly
        WHERE hour >= NOW() - MAKE_INTERVAL(hours => $1)
        ORDER BY device_id, hour
        """,
        hours,
    )
    return [CurrentPoint(**dict(r)) for r in rows]


async def fetch_recent_voltage(
    conn: DBConnection,
    hours: int = 1,
) -> list[VoltagePoint]:
    rows = await conn.fetch(
        """
        SELECT hour, device_id, device_name, room_name, avg_voltage
        FROM plug_voltage_hourly
        WHERE hour >= NOW() - MAKE_INTERVAL(hours => $1)
        ORDER BY device_id, hour
        """,
        hours,
    )
    return [VoltagePoint(**dict(r)) for r in rows]


async def fetch_plug_energy_hourly(
    conn: DBConnection,
    since: datetime,
) -> pd.DataFrame:
    """plug_energy_hourly rows since `since`, shaped for energy.gapfill_watts.

    Not plug_power_hourly: plug readings are change-only, so an idle hour has no row
    there, and avg_power alone cannot say what the plug drew during it.
    """
    rows = await conn.fetch(
        """
        SELECT hour, device_id, avg_power, last_power
        FROM plug_energy_hourly
        WHERE hour >= $1
        ORDER BY device_id, hour
        """,
        since,
    )
    df = pd.DataFrame([dict(r) for r in rows], columns=pd.Index(HOURLY_COLUMNS))
    if not df.empty:
        df["hour"] = pd.to_datetime(df["hour"], utc=True)
        df["device_id"] = df["device_id"].astype("int64")
        df[["avg_power", "last_power"]] = df[["avg_power", "last_power"]].astype("float64")
    return df


async def fetch_device_names(conn: DBConnection, device_ids: list[int]) -> dict[int, str]:
    rows = await conn.fetch(
        "SELECT device_id, device_name FROM devices WHERE device_id = ANY($1::int[])",
        device_ids,
    )
    return {r["device_id"]: r["device_name"] for r in rows}


async def fetch_energy_anomaly_devices(conn: DBConnection, hour: datetime) -> set[int]:
    """Plugs already flagged for `hour` — the same hour is scored on two runs."""
    rows = await conn.fetch(
        """
        SELECT device_id FROM facts
        WHERE fact_type = 'ml_anomaly_energy'
          AND time >= $1
          AND metadata->>'hour' = $2
        """,
        hour,
        hour.isoformat(),
    )
    return {r["device_id"] for r in rows}


async def fetch_issued_forecasts(conn: DBConnection, issued_for: date) -> set[int | None]:
    """Forecast facts already written for `issued_for`; None is the metered total.

    Checked per device so a run that died half-way resumes without duplicates.
    """
    rows = await conn.fetch(
        """
        SELECT device_id FROM facts
        WHERE fact_type = 'ml_forecast_energy'
          AND time >= $1::date - 1
          AND metadata->>'issued_for' = $2
        """,
        issued_for,
        issued_for.isoformat(),
    )
    return {r["device_id"] for r in rows}


@dataclass(frozen=True, slots=True)
class TemperaturePoint:
    hour: datetime
    device_id: int
    device_name: str
    room_name: str
    avg_value: float
    min_value: float
    max_value: float


@dataclass(frozen=True, slots=True)
class WashReading:
    time: datetime
    power_w: float


async def fetch_wash_readings(
    conn: DBConnection,
    device_id: int,
    hours: int = 6,
) -> list[WashReading]:
    rows = await conn.fetch(
        """
        SELECT time, value_num AS power_w
        FROM sensor_readings
        WHERE device_id = $1 AND property = 'power'
          AND value_num IS NOT NULL
          AND time >= NOW() - MAKE_INTERVAL(hours => $2)
        ORDER BY time
        """,
        device_id,
        hours,
    )
    return [WashReading(time=r["time"], power_w=r["power_w"]) for r in rows]


async def fetch_latest_wash_fact_time(
    conn: DBConnection,
    device_id: int,
) -> datetime | None:
    row = await conn.fetchrow(
        """
        SELECT time FROM facts
        WHERE device_id = $1 AND fact_type = 'wash_cycle_summary'
        ORDER BY time DESC LIMIT 1
        """,
        device_id,
    )
    return row["time"] if row else None


async def fetch_recent_temperatures(
    conn: DBConnection,
    hours: int = 1,
) -> list[TemperaturePoint]:
    rows = await conn.fetch(
        """
        SELECT hour, device_id, device_name, room_name,
               avg_value, min_value, max_value
        FROM temp_hour_avg
        WHERE hour >= NOW() - MAKE_INTERVAL(hours => $1)
        ORDER BY device_id, hour
        """,
        hours,
    )
    return [TemperaturePoint(**dict(r)) for r in rows]


# ── thermal assessment ──────────────────────────────────────────────────────

# THERMO devices carry the ingester's tado-local poll; their bare `value` is the HC3
# setpoint mirror, which `target_temp` already covers.
THERMO_PROPERTIES = ["heating", "target_temp", "window_open"]


@dataclass(frozen=True, slots=True)
class ThermalReading:
    time: datetime
    device_id: int
    device_name: str
    device_type: str
    room_name: str | None
    property: str
    value_num: float | None
    value_text: str | None


async def fetch_thermal_readings(
    conn: DBConnection,
    start: datetime,
    end: datetime,
    outdoor_device_id: int,
    seed_days: int = 30,
) -> list[ThermalReading]:
    """Indoor TEMP, outdoor, DOOR/WINDOW and Tado THERMO readings in [start, end), ascending,
    plus the last reading of each series before `start`.

    Every series is change-only, so without that seed a door closed (or a setpoint set)
    days ago would have no state at the start of the window. `seed_days` reaches across
    the whole 30-day raw retention because a Tado setpoint can sit unchanged for weeks.
    """
    rows = await conn.fetch(
        """
        WITH dev AS (
            SELECT device_id, device_name, device_type, room_name
            FROM devices
            WHERE (device_type = 'TEMP' AND room_name IS DISTINCT FROM 'Exterior')
               OR device_id = $3
               OR device_type IN ('DOOR', 'WINDOW', 'THERMO')
        ),
        wanted AS (
            SELECT r.time, r.device_id, d.device_name, d.device_type, d.room_name,
                   r.property, r.value_num, r.value_text
            FROM sensor_readings r
            JOIN dev d USING (device_id)
            WHERE r.time >= $1 - MAKE_INTERVAL(days => $4) AND r.time < $2
              AND ((d.device_type = 'THERMO' AND r.property = ANY($5::text[]))
                OR (d.device_type <> 'THERMO' AND r.property = 'value'))
        )
        SELECT * FROM wanted WHERE time >= $1
        UNION ALL
        SELECT * FROM (
            SELECT DISTINCT ON (device_id, property) *
            FROM wanted WHERE time < $1
            ORDER BY device_id, property, time DESC
        ) seed
        ORDER BY time
        """,
        start,
        end,
        outdoor_device_id,
        seed_days,
        THERMO_PROPERTIES,
    )
    return [ThermalReading(**dict(r)) for r in rows]


@dataclass(frozen=True, slots=True)
class AcFact:
    time: datetime
    fact_type: str
    mode_name: str
    room_name: str | None


async def fetch_ac_facts(conn: DBConnection, start: datetime, end: datetime) -> list[AcFact]:
    """midea-bridge transition facts, ascending, from 2 days before `start` so a session
    already running when the window opens is paired with its start."""
    rows = await conn.fetch(
        """
        SELECT f.time, f.fact_type, COALESCE(f.metadata->>'mode_name', '') AS mode_name,
               d.room_name
        FROM facts f
        LEFT JOIN devices d ON d.device_id = f.device_id
        WHERE f.fact_type IN ('ac_started', 'ac_stopped', 'ac_settings_changed')
          AND f.time >= $1 - INTERVAL '2 days' AND f.time < $2
        ORDER BY f.time
        """,
        start,
        end,
    )
    return [AcFact(**dict(r)) for r in rows]


async def fetch_thermal_history(conn: DBConnection, days: int) -> list[dict]:
    """Metadata of earlier ml_thermal_room facts — the per-room baselines."""
    rows = await conn.fetch(
        """
        SELECT metadata::text AS metadata FROM facts
        WHERE fact_type = 'ml_thermal_room'
          AND time >= NOW() - MAKE_INTERVAL(days => $1)
        """,
        days,
    )
    return [json.loads(r["metadata"]) for r in rows]
