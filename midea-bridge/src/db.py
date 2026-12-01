from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import TYPE_CHECKING, TypeAlias

import asyncpg
import structlog

from .config import settings

if TYPE_CHECKING:
    from asyncpg import Connection, Record
    from asyncpg.pool import PoolConnectionProxy

    # pool.acquire() hands out a PoolConnectionProxy, which forwards to a real
    # Connection at runtime but is not a subclass of one — so annotating these
    # helpers as Connection rejects every actual caller.
    DBConnection: TypeAlias = Connection[Record] | PoolConnectionProxy[Record]

logger = structlog.get_logger()

_pool: asyncpg.Pool | None = None
# Guards pool creation. get_pool() is a check-then-await-then-set singleton;
# without this lock, two coroutines racing past the None-check (the startup
# task's register_devices() and an early inbound send_command → record()) can
# each await create_pool() and the second assignment leaks the first pool.
_pool_lock = asyncio.Lock()


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        async with _pool_lock:
            if _pool is None:
                # Only the poll loop and the command handler write, and both
                # are short-lived — two connections is ample.
                _pool = await asyncpg.create_pool(
                    dsn=settings.postgres_dsn, min_size=1, max_size=2,
                )
                logger.info("database_pool_created")
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database_pool_closed")


async def ensure_device(
    conn: DBConnection,
    device_id: int,
    device_name: str,
    device_type: str,
    room_id: int | None,
    room_name: str | None,
) -> None:
    """Register an HC3 device so facts satisfy the devices foreign key.

    Same statement as ingester/src/db.py's upsert_device — the ingester only
    registers devices that publish over MQTT, and the Midea QuickApp parent
    does not.
    """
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
        device_id,
        device_name,
        device_type,
        room_id,
        room_name,
    )


async def insert_fact(
    conn: DBConnection,
    time: datetime,
    device_id: int | None,
    fact_type: str,
    description: str,
    metadata: dict[str, object],
) -> None:
    await conn.execute(
        """
        INSERT INTO facts (time, device_id, fact_type, description, metadata)
        VALUES ($1, $2, $3, $4, $5::jsonb)
        """,
        time,
        device_id,
        fact_type,
        description,
        json.dumps(metadata),
    )
