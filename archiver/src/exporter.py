from __future__ import annotations

import io
from datetime import date, datetime, timedelta, timezone

import asyncpg
import pyarrow as pa
import pyarrow.parquet as pq
import structlog

from .config import settings
from .storage import get_client, ensure_bucket, object_exists, upload_parquet

logger = structlog.get_logger()

# Schema for sensor_readings parquet files
READINGS_SCHEMA = pa.schema([
    ("time", pa.timestamp("us", tz="UTC")),
    ("device_id", pa.int32()),
    ("property", pa.string()),
    ("value_num", pa.float64()),
    ("value_text", pa.string()),
    ("unit", pa.string()),
])

# Schema for facts parquet files
FACTS_SCHEMA = pa.schema([
    ("id", pa.int64()),
    ("time", pa.timestamp("us", tz="UTC")),
    ("device_id", pa.int32()),
    ("fact_type", pa.string()),
    ("description", pa.string()),
    ("metadata", pa.string()),  # JSONB stored as JSON string
])


def _rows_to_parquet(rows: list[asyncpg.Record], schema: pa.Schema) -> bytes:
    """Convert asyncpg rows to a Parquet file in memory."""
    columns: dict[str, list] = {field.name: [] for field in schema}
    for row in rows:
        for field in schema:
            columns[field.name].append(row[field.name])

    table = pa.table(columns, schema=schema)

    buf = io.BytesIO()
    pq.write_table(table, buf, compression="zstd")
    return buf.getvalue()


def _object_name(table: str, day: date) -> str:
    """Build cold-storage object path: {table}/YYYY/MM/DD/data.parquet"""
    return f"{table}/{day:%Y}/{day:%m}/{day:%d}/data.parquet"


async def _archive_table_day(
    conn: asyncpg.Connection,
    client,
    table: str,
    schema: pa.Schema,
    day: date,
    query: str,
) -> int:
    """Archive a single day of a table. Returns row count (0 if skipped)."""
    obj_name = _object_name(table, day)

    if object_exists(client, obj_name):
        logger.debug("already_archived", table=table, day=str(day))
        return 0

    day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    day_end = day_start + timedelta(days=1)

    rows = await conn.fetch(query, day_start, day_end)

    if not rows:
        logger.debug("no_data", table=table, day=str(day))
        return 0

    parquet_bytes = _rows_to_parquet(rows, schema)
    upload_parquet(client, obj_name, parquet_bytes)

    logger.info(
        "day_archived",
        table=table,
        day=str(day),
        rows=len(rows),
        parquet_size=len(parquet_bytes),
    )
    return len(rows)


async def run_archive() -> None:
    """Main archive job: export stale data to cold storage as Parquet files."""
    logger.info("archive_starting", archive_after_days=settings.archive_after_days)

    client = get_client()
    ensure_bucket(client)

    conn = await asyncpg.connect(dsn=settings.postgres_dsn)

    try:
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=settings.archive_after_days)

        # Find the earliest data still in the DB
        earliest_row = await conn.fetchrow(
            "SELECT MIN(time) AS min_time FROM sensor_readings"
        )
        earliest_time = earliest_row["min_time"] if earliest_row else None

        if earliest_time is None:
            logger.info("archive_skipped", reason="no_readings_in_db")
            return

        # Archive each day from earliest to cutoff
        current_day = earliest_time.date()
        cutoff_day = cutoff.date()

        total_readings = 0
        total_facts = 0

        while current_day < cutoff_day:
            readings_count = await _archive_table_day(
                conn,
                client,
                "sensor_readings",
                READINGS_SCHEMA,
                current_day,
                """
                SELECT time, device_id, property, value_num, value_text, unit
                FROM sensor_readings
                WHERE time >= $1 AND time < $2
                ORDER BY time
                """,
            )
            total_readings += readings_count

            facts_count = await _archive_table_day(
                conn,
                client,
                "facts",
                FACTS_SCHEMA,
                current_day,
                """
                SELECT id, time, device_id, fact_type, description,
                       metadata::text AS metadata
                FROM facts
                WHERE time >= $1 AND time < $2
                ORDER BY time
                """,
            )
            total_facts += facts_count

            current_day += timedelta(days=1)

        logger.info(
            "archive_complete",
            total_readings_archived=total_readings,
            total_facts_archived=total_facts,
            days_processed=(cutoff_day - earliest_time.date()).days,
        )

    finally:
        await conn.close()
