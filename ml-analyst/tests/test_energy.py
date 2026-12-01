from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from src.energy import build_forecasts, describe, gapfill_watts

TZ = "Europe/Bucharest"


def _steady_watts(device_id: int, watts: float, start_local: str, end_local: str) -> pd.DataFrame:
    """A plug drawing `watts` every hour between two local midnights."""
    hours = pd.date_range(
        pd.Timestamp(start_local, tz=TZ).tz_convert("UTC"),
        pd.Timestamp(end_local, tz=TZ).tz_convert("UTC"),
        freq="h",
        inclusive="left",
    )
    return pd.DataFrame({"device_id": device_id, "hour": hours, "watts": watts, "reported": True})


def _config(devices: dict[int, dict], total_devices: list[int]) -> dict:
    return {
        "version": "2026-09-30",
        "tz": TZ,
        "horizon_days": 7,
        "devices": devices,
        "total": {"devices": total_devices, "backtest_mae": 0.5, "resid_q_week": [-2.0, 3.0]},
    }


def test_gapfill_parity_with_training_copy() -> None:
    hourly = pd.DataFrame(
        {
            "hour": [pd.Timestamp("2026-09-01 00:00", tz="UTC")],
            "device_id": [181],
            "avg_power": [80.0],
            "last_power": [60.0],
        }
    )
    out = gapfill_watts(hourly, pd.Timestamp("2026-09-01 03:00", tz="UTC"))
    assert list(out["watts"]) == [80.0, 60.0, 60.0]


def test_build_forecasts_projects_month_from_measured_plus_forecast() -> None:
    # 100 W flat = 2.4 kWh/day. Issued on Sep 20 → 19 measured days + 11 forecast days.
    watts = pd.concat(
        [
            _steady_watts(181, 100.0, "2026-08-01", "2026-09-20"),
            _steady_watts(185, 50.0, "2026-08-01", "2026-09-20"),
        ]
    )
    cfg = {"method": "mean7", "resid_q_week": [-1.0, 1.0], "backtest_mae": 0.2}
    forecasts = build_forecasts(watts, date(2026, 9, 20), _config({181: cfg, 185: cfg}, [181, 185]))

    fridge = next(f for f in forecasts if f.device_id == 181)
    assert fridge.week_kwh == pytest.approx(7 * 2.4)
    assert fridge.week_range == pytest.approx((7 * 2.4 - 1.0, 7 * 2.4 + 1.0))
    assert fridge.month_to_date_kwh == pytest.approx(19 * 2.4)
    assert fridge.month_projection_kwh == pytest.approx(30 * 2.4)
    assert [d for d, _ in fridge.days][0] == date(2026, 9, 20)

    total = forecasts[-1]
    assert total.device_id is None
    assert total.week_kwh == pytest.approx(7 * (2.4 + 1.2))
    assert total.month_projection_kwh == pytest.approx(30 * 3.6)
    assert total.week_range == pytest.approx((7 * 3.6 - 2.0, 7 * 3.6 + 3.0))


def test_on_the_first_the_whole_month_is_forecast() -> None:
    watts = _steady_watts(181, 100.0, "2026-08-15", "2026-10-01")
    forecasts = build_forecasts(watts, date(2026, 10, 1), _config({181: {"method": "mean7"}}, [181]))
    fridge = forecasts[0]
    assert fridge.month == date(2026, 10, 1)
    assert fridge.month_to_date_kwh == 0.0
    assert fridge.month_projection_kwh == pytest.approx(31 * 2.4)
    assert "October projected at ~74 kWh" in describe(fridge, "PLUG fridge")


def test_total_band_is_dropped_when_a_plug_is_missing() -> None:
    # The total's error band was backtested over 181+185; today only 181 forecasts.
    watts = _steady_watts(181, 100.0, "2026-08-01", "2026-09-20")
    forecasts = build_forecasts(
        watts, date(2026, 9, 20), _config({181: {"method": "mean7"}, 185: {"method": "mean7"}}, [181, 185])
    )
    assert [f.device_id for f in forecasts] == [181, None]
    assert forecasts[-1].week_range is None


def test_unknown_hours_are_counted_not_billed() -> None:
    watts = _steady_watts(181, 100.0, "2026-08-01", "2026-09-20")
    in_sept = watts["hour"] >= pd.Timestamp("2026-09-10", tz=TZ)
    watts.loc[in_sept[in_sept].index[:5], "watts"] = np.nan
    fridge = build_forecasts(watts, date(2026, 9, 20), _config({181: {"method": "mean7"}}, [181]))[0]
    assert fridge.month_to_date_unknown_hours == 5
    assert fridge.month_to_date_kwh == pytest.approx(19 * 2.4 - 0.5)


def test_describe_mentions_range_and_month_to_date() -> None:
    watts = _steady_watts(181, 100.0, "2026-08-01", "2026-09-20")
    cfg = {"method": "mean7", "resid_q_week": [-1.0, 1.0]}
    fridge = build_forecasts(watts, date(2026, 9, 20), _config({181: cfg}, [181]))[0]
    text = describe(fridge, "PLUG fridge")
    assert text == (
        "PLUG fridge: ~16.8 kWh expected over the next 7 days (80% range 15.8–17.8); "
        "September on track for ~72 kWh (45.6 so far)."
    )


def test_week_range_always_contains_the_point() -> None:
    # A method that under-forecast every backtest week: both residual percentiles > 0.
    watts = _steady_watts(193, 20.0, "2026-08-01", "2026-09-20")
    cfg = {"method": "mean7", "resid_q_week": [0.9, 3.1]}
    washing = build_forecasts(watts, date(2026, 9, 20), _config({193: cfg}, [193]))[0]
    assert washing.week_range is not None
    lo, hi = washing.week_range
    assert lo <= washing.week_kwh <= hi
    assert hi == pytest.approx(washing.week_kwh + 3.1)


def test_gapfill_stops_carrying_a_nonidle_plug_past_the_cap() -> None:
    # Guards the pandas-resolution trap: the cap is computed in nanoseconds, and
    # pandas 3 defaults timestamps to microseconds.
    hourly = pd.DataFrame(
        {
            "hour": [pd.Timestamp("2026-09-01 00:00", tz="UTC")],
            "device_id": [210],
            "avg_power": [17.0],
            "last_power": [17.0],
        }
    )
    out = gapfill_watts(hourly, pd.Timestamp("2026-09-02 03:00", tz="UTC"))
    watts = out["watts"].to_numpy()
    assert np.all(watts[:25] == 17.0)
    assert np.all(np.isnan(watts[25:]))
