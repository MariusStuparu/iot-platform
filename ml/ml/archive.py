"""Plug power history older than the live aggregate, read back from cold storage.

`plug_energy_hourly` can only be backfilled from raw `sensor_readings`, which
TimescaleDB drops at 30 days — so the aggregate starts where raw retention stood on
the day it was created (2026-08-23). The archiver has been exporting raw readings to
Garage as one Parquet file per day since 2026-02-27, so the missing months can be
rebuilt from there with the aggregate's own semantics (see energy.hourly_from_readings),
and appliance cycles can be extracted from months of history (cycles.py).
"""
from __future__ import annotations

import io
from datetime import date, timedelta

import pandas as pd
import pyarrow.parquet as pq
import structlog
from minio.error import S3Error

from .config import settings
from .upload import _get_client

logger = structlog.get_logger()


def _object_name(day: date) -> str:
    # Same layout as archiver/src/exporter.py `_object_name`.
    return f"sensor_readings/{day:%Y}/{day:%m}/{day:%d}/data.parquet"


READING_COLUMNS = ["time", "device_id", "value_num"]


def empty_readings() -> pd.DataFrame:
    return pd.DataFrame(columns=pd.Index(READING_COLUMNS))


def fetch_archived_plug_readings(device_ids: list[int], start: date, end: date) -> pd.DataFrame:
    """Raw `power` readings (time, device_id, value_num) for archived days in [start, end).

    Raw, not hourly: the same download feeds both the hourly series
    (energy.hourly_from_readings) and cycle extraction (cycles.py). Missing days (never
    archived, or before the archive began) are skipped, not errors — the gap-fill
    downstream decides what an absent hour means.
    """
    if not device_ids or start >= end:
        return empty_readings()

    client = _get_client()
    frames: list[pd.DataFrame] = []
    missing = 0
    day = start
    while day < end:
        try:
            response = client.get_object(settings.storage_bucket, _object_name(day))
            try:
                data = response.read()
            finally:
                response.close()
                response.release_conn()
        except S3Error as exc:
            if exc.code != "NoSuchKey":
                raise
            missing += 1
            day += timedelta(days=1)
            continue

        table = pq.read_table(
            io.BytesIO(data),
            columns=["time", "device_id", "property", "value_num"],
            filters=[("property", "=", "power"), ("device_id", "in", device_ids)],
        )
        frames.append(table.to_pandas()[["time", "device_id", "value_num"]])
        day += timedelta(days=1)

    if not frames:
        logger.warning("archive_no_plug_data", start=str(start), end=str(end), missing_days=missing)
        return empty_readings()

    readings = pd.concat(frames, ignore_index=True).dropna(subset=["value_num"])
    readings["time"] = pd.to_datetime(readings["time"], utc=True)
    readings["device_id"] = readings["device_id"].astype("int64")
    logger.info(
        "fetched_archived_plug_power",
        start=str(start),
        end=str(end),
        readings=len(readings),
        missing_days=missing,
    )
    return readings.sort_values("time").reset_index(drop=True)
