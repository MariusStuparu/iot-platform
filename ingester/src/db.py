from __future__ import annotations

from typing import TYPE_CHECKING, TypeAlias

import asyncpg
import structlog

from . import metrics
from .config import settings
from .models import (
    MQTTProfileMessage,
    MQTTVariableMessage,
    NormalizedReading,
)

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
            min_size=2,
            max_size=10,
        )
        logger.info("database_pool_created")
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database_pool_closed")


async def upsert_device(conn: DBConnection, reading: NormalizedReading) -> None:
    await conn.execute(
        """
        INSERT INTO devices (device_id, device_name, device_type, room_id, room_name, first_seen, last_seen)
        VALUES ($1, $2, $3, $4, $5, NOW(), NOW())
        ON CONFLICT (device_id) DO UPDATE SET
            device_name = EXCLUDED.device_name,
            device_type = EXCLUDED.device_type,
            room_id     = EXCLUDED.room_id,
            room_name   = EXCLUDED.room_name,
            last_seen   = NOW()
        """,
        reading.device_id,
        reading.device_name,
        reading.device_type,
        reading.room_id,
        reading.room_name,
    )


async def insert_reading(conn: DBConnection, reading: NormalizedReading) -> None:
    await conn.execute(
        """
        INSERT INTO sensor_readings (time, device_id, property, value_num, value_text, unit)
        VALUES ($1, $2, $3, $4, $5, $6)
        """,
        reading.time,
        reading.device_id,
        reading.property,
        reading.value_num,
        reading.value_text,
        reading.unit,
    )


async def log_error(source: str, raw_payload: str | None, error: str) -> None:
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO ingestion_errors (source, raw_payload, error)
                VALUES ($1, $2, $3)
                """,
                source,
                raw_payload,
                error,
            )
    except Exception as exc:
        logger.error("failed_to_log_error", original_error=error, exc=str(exc))
    else:
        metrics.db_errors_total.inc()


async def ingest_reading(reading: NormalizedReading, source: str = "mqtt") -> None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await upsert_device(conn, reading)
            await insert_reading(conn, reading)
    metrics.readings_ingested_total.inc()
    logger.debug(
        "reading_ingested",
        device_id=reading.device_id,
        property=reading.property,
        source=source,
    )


async def get_device_rooms() -> dict[int, tuple[int | None, str | None]]:
    """Return a mapping of device_id → (room_id, room_name) from the devices table."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT device_id, room_id, room_name FROM devices")
    return {row["device_id"]: (row["room_id"], row["room_name"]) for row in rows}


async def ensure_tables() -> None:
    """Create system-state tables if they don't exist (idempotent)."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS profiles (
                profile_id   INTEGER PRIMARY KEY,
                profile_name TEXT NOT NULL,
                active       BOOLEAN NOT NULL DEFAULT FALSE,
                last_seen    TIMESTAMPTZ DEFAULT NOW()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS global_variables (
                name        TEXT PRIMARY KEY,
                value       TEXT,
                read_only   BOOLEAN NOT NULL DEFAULT FALSE,
                last_seen   TIMESTAMPTZ DEFAULT NOW()
            )
        """)
    logger.info("system_tables_ensured")


async def upsert_profile(msg: MQTTProfileMessage) -> None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Deactivate all profiles, then activate the current one
            await conn.execute("UPDATE profiles SET active = FALSE WHERE active = TRUE")
            await conn.execute(
                """
                INSERT INTO profiles (profile_id, profile_name, active, last_seen)
                VALUES ($1, $2, TRUE, NOW())
                ON CONFLICT (profile_id) DO UPDATE SET
                    profile_name = EXCLUDED.profile_name,
                    active       = TRUE,
                    last_seen    = NOW()
                """,
                msg.profileId,
                msg.profileName,
            )
    logger.debug("profile_upserted", profile_id=msg.profileId, profile_name=msg.profileName)


async def upsert_variable(msg: MQTTVariableMessage) -> None:
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO global_variables (name, value, read_only, last_seen)
            VALUES ($1, $2, $3, NOW())
            ON CONFLICT (name) DO UPDATE SET
                value     = EXCLUDED.value,
                read_only = EXCLUDED.read_only,
                last_seen = NOW()
            """,
            msg.name,
            msg.value,
            msg.readOnly,
        )
    logger.debug("variable_upserted", name=msg.name, value=msg.value)


