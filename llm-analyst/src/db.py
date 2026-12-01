from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, TypeAlias

import asyncpg
import structlog

from .config import settings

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
            # 3 daily loops + anomaly loop + Claude consumer can each hold a conn;
            # the digest loop holds one across per-room inference. 5 gives headroom.
            max_size=5,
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
class RoomTemperature:
    room_name: str
    device_name: str
    device_id: int
    avg_value: float
    min_value: float
    max_value: float
    sample_count: int


@dataclass(frozen=True, slots=True)
class ExteriorReading:
    device_name: str
    device_type: str
    avg_value: float
    min_value: float
    max_value: float


@dataclass(frozen=True, slots=True)
class BatteryStatus:
    device_name: str
    device_id: int
    room_name: str | None
    avg_level: float
    daily_drain: float
    days_remaining: float | None
    replace_by: date | None = None


@dataclass(frozen=True, slots=True)
class MotionSummary:
    device_name: str
    room_name: str
    total_events: int


@dataclass(frozen=True, slots=True)
class LightSummary:
    device_name: str
    room_name: str
    total_on: int
    total_off: int
    avg_brightness: float | None


@dataclass(frozen=True, slots=True)
class RecentFact:
    fact_type: str
    description: str
    time: datetime


async def fetch_room_temperatures(conn: DBConnection, hours: int = 24) -> list[RoomTemperature]:
    rows = await conn.fetch(
        """
        SELECT room_name, device_name, device_id,
               AVG(avg_value) AS avg_value,
               MIN(min_value) AS min_value,
               MAX(max_value) AS max_value,
               SUM(sample_count) AS sample_count
        FROM temp_hour_avg
        WHERE hour >= NOW() - MAKE_INTERVAL(hours => $1)
        GROUP BY room_name, device_name, device_id
        ORDER BY room_name
        """,
        hours,
    )
    return [RoomTemperature(**dict(r)) for r in rows]


async def fetch_exterior_readings(conn: DBConnection, hours: int = 24) -> list[ExteriorReading]:
    rows = await conn.fetch(
        """
        SELECT device_name, device_type,
               AVG(avg_value) AS avg_value,
               MIN(min_value) AS min_value,
               MAX(max_value) AS max_value
        FROM exterior_sensors
        WHERE hour >= NOW() - MAKE_INTERVAL(hours => $1)
        GROUP BY device_name, device_type
        ORDER BY device_name
        """,
        hours,
    )
    return [ExteriorReading(**dict(r)) for r in rows]


async def fetch_battery_status(conn: DBConnection, days: int = 2) -> list[BatteryStatus]:
    """Latest ml_forecast_battery per device that has a replacement date.

    Drain and dates come from ml-analyst's regression (ml-analyst/src/battery.py), never
    computed here: `batteries_drain.daily_drain` is MAX - MIN within one day, and with one
    poll a day it is 0 or a whole coarse step — averaging the non-zero days overstated
    drain several times. Devices with no measurable drain are left out, as before.
    """
    rows = await conn.fetch(
        """
        SELECT DISTINCT ON (f.device_id)
               d.device_name,
               f.device_id,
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


async def fetch_motion_summary(conn: DBConnection, hours: int = 24) -> list[MotionSummary]:
    rows = await conn.fetch(
        """
        SELECT device_name, room_name, SUM(sample_count) AS total_events
        FROM motion_hourly
        WHERE hour >= NOW() - MAKE_INTERVAL(hours => $1)
        GROUP BY device_name, room_name
        ORDER BY total_events DESC
        """,
        hours,
    )
    return [MotionSummary(**dict(r)) for r in rows]


async def fetch_light_summary(conn: DBConnection, hours: int = 24) -> list[LightSummary]:
    rows = await conn.fetch(
        """
        SELECT device_name, room_name,
               SUM(on_count) AS total_on,
               SUM(off_count) AS total_off,
               AVG(avg_brightness) AS avg_brightness
        FROM hue_lights_hourly
        WHERE hour >= NOW() - MAKE_INTERVAL(hours => $1)
        GROUP BY device_name, room_name
        ORDER BY room_name
        """,
        hours,
    )
    return [LightSummary(**dict(r)) for r in rows]


async def fetch_recent_facts(
    conn: DBConnection,
    hours: int = 24,
    limit: int = 50,
    room_name: str | None = None,
    exclude_types: Sequence[str] = (),
) -> list[RecentFact]:
    # `<> ALL('{}')` is true, so an empty exclusion list filters nothing.
    excluded = list(exclude_types)
    if room_name is not None:
        # INNER JOIN intentionally excludes facts with device_id IS NULL —
        # system-level facts have no room association and are correctly omitted.
        rows = await conn.fetch(
            """
            SELECT f.fact_type, f.description, f.time
            FROM facts f
            JOIN devices d ON f.device_id = d.device_id
            WHERE f.time >= NOW() - MAKE_INTERVAL(hours => $1)
              AND f.fact_type NOT LIKE 'llm_%'
              AND f.fact_type <> ALL($4::text[])
              AND d.room_name = $3
            ORDER BY f.time DESC
            LIMIT $2
            """,
            hours,
            limit,
            room_name,
            excluded,
        )
    else:
        rows = await conn.fetch(
            """
            SELECT fact_type, description, time
            FROM facts
            WHERE time >= NOW() - MAKE_INTERVAL(hours => $1)
              AND fact_type NOT LIKE 'llm_%'
              AND fact_type <> ALL($3::text[])
            ORDER BY time DESC
            LIMIT $2
            """,
            hours,
            limit,
            excluded,
        )
    return [RecentFact(**dict(r)) for r in rows]


async def ensure_llm_ab_runs_table(conn: DBConnection) -> None:
    """Idempotently create the A/B comparison table (owned solely by llm-analyst)."""
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS llm_ab_runs (
            id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            ts            TIMESTAMPTZ NOT NULL DEFAULT now(),
            run_id        UUID        NOT NULL,
            analysis_type TEXT        NOT NULL,
            provider      TEXT        NOT NULL,
            model         TEXT        NOT NULL,
            room_name     TEXT,
            output        TEXT        NOT NULL,
            is_no_insight BOOLEAN     NOT NULL,
            input_tokens  INT,
            output_tokens INT,
            latency_ms    INT,
            cache_read_tokens  INT,
            cache_write_tokens INT
        )
        """
    )
    # CREATE TABLE IF NOT EXISTS is a no-op on clusters that already have the
    # table, so new columns need their own idempotent ALTER.
    await conn.execute(
        "ALTER TABLE llm_ab_runs "
        "ADD COLUMN IF NOT EXISTS cache_read_tokens INT, "
        "ADD COLUMN IF NOT EXISTS cache_write_tokens INT"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_llm_ab_runs_provider_ts "
        "ON llm_ab_runs (provider, ts)"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_llm_ab_runs_run_id ON llm_ab_runs (run_id)"
    )


async def insert_ab_run(
    conn: DBConnection,
    *,
    run_id: uuid.UUID,
    analysis_type: str,
    provider: str,
    model: str,
    room_name: str | None,
    output: str,
    is_no_insight: bool,
    input_tokens: int | None,
    output_tokens: int | None,
    latency_ms: int,
    cache_read_tokens: int | None = None,
    cache_write_tokens: int | None = None,
) -> None:
    await conn.execute(
        """
        INSERT INTO llm_ab_runs
            (run_id, analysis_type, provider, model, room_name,
             output, is_no_insight, input_tokens, output_tokens, latency_ms,
             cache_read_tokens, cache_write_tokens)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
        """,
        run_id,
        analysis_type,
        provider,
        model,
        room_name,
        output,
        is_no_insight,
        input_tokens,
        output_tokens,
        latency_ms,
        cache_read_tokens,
        cache_write_tokens,
    )


async def count_claude_today(conn: DBConnection) -> int:
    return await conn.fetchval(
        """
        SELECT count(*) FROM llm_ab_runs
        WHERE provider = 'claude'
          AND ts >= date_trunc('day', now() AT TIME ZONE 'utc') AT TIME ZONE 'utc'
        """
    )


async def fetch_thermal_assessments(
    conn: DBConnection, hours: int = 24
) -> list[tuple[dict, str]]:
    """Latest ml_thermal_room fact per room within `hours`: (metadata, description).

    ml-analyst computes these at 04:xx UTC (ml-analyst/src/thermal.py); room_thermal only
    narrates them.
    """
    rows = await conn.fetch(
        """
        SELECT DISTINCT ON (metadata->>'room_name')
               metadata::text AS metadata, description
        FROM facts
        WHERE fact_type = 'ml_thermal_room'
          AND time >= NOW() - MAKE_INTERVAL(hours => $1)
        ORDER BY metadata->>'room_name', time DESC
        """,
        hours,
    )
    return [(json.loads(r["metadata"]), r["description"]) for r in rows]
