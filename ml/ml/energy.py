"""Plug power → gap-filled hourly watts → daily kWh.

Plug readings are ingested ON CHANGE ONLY (CLAUDE.md § Z2M plug readings): an hour
with no row means "power unchanged since the last reading", not zero and not
missing. Every energy model in this package therefore trains on the same gap-filled
hourly series the mailer bills from (mailer/src/queries.py `_HOURLY_WATTS_CTE`):

  - an hour with readings uses their average (`avg_power`);
  - an empty hour carries the last reported wattage (`last_power`) forward;
  - the carry stops after CARRY_FORWARD_CAP_HOURS of silence — past that the plug is
    assumed offline and the hour is unknown (NaN), not billed at a stale wattage.

One deliberate difference from the mailer: a plug whose last reading was idle
(<= IDLE_WATTS) keeps carrying past the cap. An idle plug reports nothing for days —
the washing machine sits at 0 W between loads, the dishwasher's FGWP102 at ~1.3 W
standby — and without this rule most of their history reads as "offline" and drops
out of training. The cost is bounded: a plug that really went offline while idle
carries at most 5 W ≈ 0.12 kWh/day.

ml-analyst/src/energy.py duplicates these functions for inference (no shared library
between services, by design). Keep the two in step — a model trained on one series
definition and scored on another silently mis-scores.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import cast

import numpy as np
import pandas as pd

CARRY_FORWARD_CAP_HOURS = 24
IDLE_WATTS = 5.0
# A local day is "complete" when at most this many of its hours are unknown. Days
# above it are NaN in the daily series: a partly-measured day reads as a low day.
MAX_UNKNOWN_HOURS_PER_DAY = 2

HOURLY_COLUMNS = ["hour", "device_id", "avg_power", "last_power"]


def hourly_from_readings(readings: pd.DataFrame) -> pd.DataFrame:
    """Raw `(time, device_id, value_num)` power readings → plug_energy_hourly's shape.

    Mirrors the continuous aggregate exactly (migration 011): UTC hour buckets,
    `AVG(value_num)` and `LAST(value_num, time)`. Checked against the live aggregate
    on 1,183 overlapping hours — identical to float precision.
    """
    if readings.empty:
        return empty_hourly()
    df = readings.sort_values("time").assign(hour=lambda d: d["time"].dt.floor("h"))
    out = (
        df.groupby(["device_id", "hour"])["value_num"]
        .agg(avg_power="mean", last_power="last")
        .reset_index()
    )
    return cast(pd.DataFrame, out[HOURLY_COLUMNS])


def empty_hourly() -> pd.DataFrame:
    return pd.DataFrame(columns=pd.Index(HOURLY_COLUMNS))


def merge_hourly(archived: pd.DataFrame, live: pd.DataFrame) -> pd.DataFrame:
    """Archive-derived hours before the live aggregate's first hour, the aggregate after.

    The aggregate is authoritative wherever it exists; the archive only extends it
    backwards past the 30-day raw retention it was backfilled from.
    """
    if live.empty:
        merged = archived
    elif archived.empty:
        merged = live
    else:
        cutoff = live["hour"].min()
        merged = pd.concat([archived[archived["hour"] < cutoff], live], ignore_index=True)
    return cast(pd.DataFrame, merged[HOURLY_COLUMNS]).sort_values(["device_id", "hour"]).reset_index(drop=True)


def gapfill_watts(hourly: pd.DataFrame, end: datetime) -> pd.DataFrame:
    """Every hour from each device's first reading up to (excluding) `end`.

    Returns columns `device_id, hour, watts, reported`. `watts` is NaN for unknown
    hours; `reported` is True when the hour had at least one reading.
    """
    frames: list[pd.DataFrame] = []
    cap_ns = CARRY_FORWARD_CAP_HOURS * 3_600_000_000_000
    for device_id, g in hourly.groupby("device_id"):
        start = g["hour"].min()
        if start >= end:
            continue
        # Fix the resolution before using asi8: pandas 3 infers microseconds where
        # pandas 2 used nanoseconds, and cap_ns is in nanoseconds — without this the
        # 24h cap silently becomes ~1000 days and offline plugs bill forever.
        idx = pd.date_range(start, end - timedelta(hours=1), freq="h").as_unit("ns")
        s = g.set_index("hour").reindex(idx)
        avg = s["avg_power"].to_numpy(dtype=np.float64)
        reported = ~np.isnan(avg)
        carried = pd.Series(s["last_power"].to_numpy(dtype=np.float64)).ffill().to_numpy()
        # Nanosecond epoch of the last hour that had a reading, carried forward.
        last_seen = pd.Series(np.where(reported, idx.asi8, np.nan)).ffill().to_numpy()
        carry_ok = (idx.asi8 - last_seen <= cap_ns) | (carried <= IDLE_WATTS)
        watts = np.where(reported, avg, np.where(carry_ok, carried, np.nan))
        frames.append(
            pd.DataFrame(
                {
                    "device_id": int(device_id),  # pyright: ignore[reportArgumentType]
                    "hour": idx,
                    "watts": watts,
                    "reported": reported,
                }
            )
        )
    if not frames:
        return pd.DataFrame(columns=pd.Index(["device_id", "hour", "watts", "reported"]))
    return pd.concat(frames, ignore_index=True)


def daily_kwh(watts: pd.DataFrame, tz: str) -> pd.DataFrame:
    """Gap-filled hourly watts → one column of kWh per device, indexed by local date.

    A day is NaN when more than MAX_UNKNOWN_HOURS_PER_DAY of its hours are unknown or
    it has fewer than 23 hours in the data (the first/last partial day; 23 rather
    than 24 so a DST spring-forward day still counts).
    """
    if watts.empty:
        return pd.DataFrame()
    local = watts["hour"].dt.tz_convert(tz)
    df = watts.assign(day=local.dt.tz_localize(None).dt.normalize())
    agg = cast(
        pd.DataFrame,
        df.groupby(["device_id", "day"]).agg(
            wh=("watts", "sum"),
            unknown=("watts", lambda x: int(x.isna().sum())),
            hours=("watts", "size"),
        ),
    )
    complete = (agg["unknown"].to_numpy() <= MAX_UNKNOWN_HOURS_PER_DAY) & (agg["hours"].to_numpy() >= 23)
    kwh = pd.Series(
        np.where(complete, agg["wh"].to_numpy(dtype=np.float64) / 1000.0, np.nan), index=agg.index
    )
    table = kwh.unstack("device_id").sort_index()
    table.columns = [int(c) for c in table.columns]
    return table
