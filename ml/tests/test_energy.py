from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.energy import (
    CARRY_FORWARD_CAP_HOURS,
    daily_kwh,
    gapfill_watts,
    hourly_from_readings,
    merge_hourly,
)

UTC = "UTC"


def _ts(s: str) -> pd.Timestamp:
    return pd.Timestamp(s, tz=UTC)


def _hourly(rows: list[tuple[str, int, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(
        [(_ts(h), d, a, last) for h, d, a, last in rows],
        columns=pd.Index(["hour", "device_id", "avg_power", "last_power"]),
    )


def test_hourly_from_readings_matches_aggregate_semantics() -> None:
    readings = pd.DataFrame(
        {
            "time": [_ts("2026-09-01 10:05"), _ts("2026-09-01 10:40"), _ts("2026-09-01 10:20"), _ts("2026-09-01 11:01")],
            "device_id": [181, 181, 181, 181],
            "value_num": [100.0, 50.0, 30.0, 7.0],
        }
    )
    out = hourly_from_readings(readings)
    first = out.iloc[0]
    assert first["hour"] == _ts("2026-09-01 10:00")
    assert first["avg_power"] == pytest.approx(60.0)  # sample mean, like AVG()
    assert first["last_power"] == 50.0  # latest by time, not by row order
    assert out.iloc[1]["last_power"] == 7.0


def test_merge_hourly_prefers_live_aggregate_from_its_first_hour() -> None:
    archived = _hourly([("2026-08-22 23:00", 1, 10, 10), ("2026-08-23 12:00", 1, 999, 999)])
    live = _hourly([("2026-08-23 12:00", 1, 20, 20), ("2026-08-23 13:00", 1, 30, 30)])
    merged = merge_hourly(archived, live)
    assert list(merged["avg_power"]) == [10, 20, 30]


def test_gapfill_carries_last_power_into_silent_hours() -> None:
    hourly = _hourly([("2026-09-01 00:00", 1, 80.0, 60.0)])
    out = gapfill_watts(hourly, _ts("2026-09-01 03:00"))
    assert list(out["watts"]) == [80.0, 60.0, 60.0]  # the hour's avg, then the LAST value
    assert list(out["reported"]) == [True, False, False]


def test_gapfill_stops_carrying_a_nonidle_plug_past_the_cap() -> None:
    hourly = _hourly([("2026-09-01 00:00", 1, 17.0, 17.0)])
    out = gapfill_watts(hourly, _ts("2026-09-01 00:00") + pd.Timedelta(hours=CARRY_FORWARD_CAP_HOURS + 3))
    watts = out["watts"].to_numpy()
    assert np.all(watts[: CARRY_FORWARD_CAP_HOURS + 1] == 17.0)
    assert np.all(np.isnan(watts[CARRY_FORWARD_CAP_HOURS + 1 :]))  # offline, not billed


def test_gapfill_keeps_carrying_an_idle_plug_past_the_cap() -> None:
    # The washing machine sits at 0 W for days between loads and reports nothing.
    hourly = _hourly([("2026-09-01 00:00", 193, 400.0, 0.0)])
    out = gapfill_watts(hourly, _ts("2026-09-04 00:00"))
    assert out["watts"].isna().sum() == 0
    assert out["watts"].iloc[-1] == 0.0


def test_daily_kwh_sums_local_days_and_blanks_incomplete_ones() -> None:
    # 2026-09-01 local (Europe/Bucharest, UTC+3) = 2026-08-31 21:00 .. 2026-09-01 21:00 UTC
    hours = pd.date_range("2026-08-31 21:00", periods=48, freq="h", tz=UTC)
    watts = pd.DataFrame({"device_id": 1, "hour": hours, "watts": 100.0, "reported": True})
    watts.loc[30:32, "watts"] = np.nan  # three unknown hours on the second day
    daily = daily_kwh(watts, "Europe/Bucharest")
    assert daily.loc[pd.Timestamp("2026-09-01"), 1] == pytest.approx(2.4)
    assert np.isnan(daily.loc[pd.Timestamp("2026-09-02"), 1])


def test_daily_kwh_counts_a_dst_spring_forward_day() -> None:
    # 2026-03-29 in Bucharest has 23 hours.
    start = pd.Timestamp("2026-03-29", tz="Europe/Bucharest").tz_convert(UTC)
    hours = pd.date_range(start, periods=23, freq="h")
    watts = pd.DataFrame({"device_id": 1, "hour": hours, "watts": 1000.0, "reported": True})
    daily = daily_kwh(watts, "Europe/Bucharest")
    assert daily.loc[pd.Timestamp("2026-03-29"), 1] == pytest.approx(23.0)
