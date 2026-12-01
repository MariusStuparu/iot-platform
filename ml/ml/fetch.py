from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import asyncpg
import pandas as pd
import structlog

from .config import settings
from .energy import HOURLY_COLUMNS

logger = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class TemperatureRow:
    hour: datetime
    device_id: int
    device_name: str
    room_name: str
    avg_value: float
    min_value: float
    max_value: float
    sample_count: int


@dataclass(frozen=True, slots=True)
class ExteriorRow:
    hour: datetime
    device_id: int
    device_name: str
    avg_value: float
    sample_count: int


@dataclass(frozen=True, slots=True)
class PlugDevice:
    device_id: int
    device_name: str
    room_name: str


async def fetch_plug_devices() -> list[PlugDevice]:
    """PLUG devices only — the AMP/VOLT meter children have their own device_type."""
    conn = await asyncpg.connect(settings.postgres_dsn)
    try:
        rows = await conn.fetch(
            """
            SELECT device_id, device_name, COALESCE(room_name, '') AS room_name
            FROM devices
            WHERE device_type = 'PLUG'
            ORDER BY device_id
            """
        )
        return [PlugDevice(**dict(r)) for r in rows]
    finally:
        await conn.close()


async def fetch_plug_energy_hourly(days: int) -> pd.DataFrame:
    """plug_energy_hourly rows (hour, device_id, avg_power, last_power) for `days`.

    Not plug_power_hourly: its avg_power alone cannot gap-fill the idle hours that
    change-only ingestion leaves empty — see energy.py.
    """
    conn = await asyncpg.connect(settings.postgres_dsn)
    try:
        rows = await conn.fetch(
            """
            SELECT hour, device_id, avg_power, last_power
            FROM plug_energy_hourly
            WHERE hour >= NOW() - MAKE_INTERVAL(days => $1)
            ORDER BY device_id, hour
            """,
            days,
        )
    finally:
        await conn.close()
    df = pd.DataFrame([dict(r) for r in rows], columns=pd.Index(HOURLY_COLUMNS))
    if not df.empty:
        df["hour"] = pd.to_datetime(df["hour"], utc=True)
        df["device_id"] = df["device_id"].astype("int64")
        df[["avg_power", "last_power"]] = df[["avg_power", "last_power"]].astype("float64")
    logger.info("fetched_plug_energy_hourly", rows=len(df), days=days)
    return df


async def fetch_plug_power_readings(device_ids: list[int]) -> pd.DataFrame:
    """Every retained raw `power` reading (time, device_id, value_num) for these plugs.

    Raw retention is 30 days; older readings come from the archive (archive.py).
    """
    conn = await asyncpg.connect(settings.postgres_dsn)
    try:
        rows = await conn.fetch(
            """
            SELECT time, device_id, value_num
            FROM sensor_readings
            WHERE property = 'power'
              AND device_id = ANY($1::int[])
              AND value_num IS NOT NULL
            ORDER BY time
            """,
            device_ids,
        )
    finally:
        await conn.close()
    df = pd.DataFrame([dict(r) for r in rows], columns=pd.Index(["time", "device_id", "value_num"]))
    if not df.empty:
        df["time"] = pd.to_datetime(df["time"], utc=True)
        df["device_id"] = df["device_id"].astype("int64")
        df["value_num"] = df["value_num"].astype("float64")
    logger.info("fetched_plug_power_readings", rows=len(df), devices=len(device_ids))
    return df


async def fetch_temperature_history(days: int = 90) -> list[TemperatureRow]:
    conn = await asyncpg.connect(settings.postgres_dsn)
    try:
        rows = await conn.fetch(
            """
            SELECT hour, device_id, device_name, room_name,
                   avg_value, min_value, max_value, sample_count
            FROM temp_hour_avg
            WHERE hour >= NOW() - MAKE_INTERVAL(days => $1)
            ORDER BY device_id, hour
            """,
            days,
        )
        result = [TemperatureRow(**dict(r)) for r in rows]
        logger.info("fetched_temperature_history", rows=len(result), days=days)
        return result
    finally:
        await conn.close()


@dataclass(frozen=True, slots=True)
class CurrentRow:
    hour: datetime
    device_id: int
    device_name: str
    room_name: str
    avg_current: float
    sample_count: int


@dataclass(frozen=True, slots=True)
class VoltageRow:
    hour: datetime
    device_id: int
    device_name: str
    room_name: str
    avg_voltage: float
    sample_count: int


async def fetch_current_history(days: int = 90) -> list[CurrentRow]:
    conn = await asyncpg.connect(settings.postgres_dsn)
    try:
        rows = await conn.fetch(
            """
            SELECT hour, device_id, device_name, room_name, avg_current, sample_count
            FROM plug_current_hourly
            WHERE hour >= NOW() - MAKE_INTERVAL(days => $1)
            ORDER BY device_id, hour
            """,
            days,
        )
        result = [CurrentRow(**dict(r)) for r in rows]
        logger.info("fetched_current_history", rows=len(result), days=days)
        return result
    finally:
        await conn.close()


async def fetch_voltage_history(days: int = 90) -> list[VoltageRow]:
    conn = await asyncpg.connect(settings.postgres_dsn)
    try:
        rows = await conn.fetch(
            """
            SELECT hour, device_id, device_name, room_name, avg_voltage, sample_count
            FROM plug_voltage_hourly
            WHERE hour >= NOW() - MAKE_INTERVAL(days => $1)
            ORDER BY device_id, hour
            """,
            days,
        )
        result = [VoltageRow(**dict(r)) for r in rows]
        logger.info("fetched_voltage_history", rows=len(result), days=days)
        return result
    finally:
        await conn.close()


async def fetch_exterior_history(days: int = 90) -> list[ExteriorRow]:
    conn = await asyncpg.connect(settings.postgres_dsn)
    try:
        rows = await conn.fetch(
            """
            SELECT hour, device_id, device_name, avg_value, sample_count
            FROM exterior_sensors
            WHERE hour >= NOW() - MAKE_INTERVAL(days => $1)
              AND device_type = 'TEMP'
            ORDER BY hour
            """,
            days,
        )
        result = [ExteriorRow(**dict(r)) for r in rows]
        logger.info("fetched_exterior_history", rows=len(result), days=days)
        return result
    finally:
        await conn.close()
