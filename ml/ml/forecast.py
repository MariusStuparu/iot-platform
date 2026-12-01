"""Daily kWh forecasting per plug, plus the whole-metered-house total.

"Training" here is model *selection*, not fitting: for each plug a rolling-origin
backtest scores a handful of baseline forecasters on the device's own recent history
and keeps the one with the lowest MAE, together with the empirical spread of its
errors (used as the forecast's 80% range).

Why baselines and not a learned regressor: on 2026-09-30, with ~160 days of history,
a HistGradientBoostingRegressor on the same daily features (weekday, horizon,
7/28-day means, 14-day median, same-weekday mean, last value) did not beat the best
baseline on any plug — e.g. fridge MAE 0.25 vs 0.19 kWh/day (trailing 7-day mean),
computers 0.74 vs 0.64 (same-weekday mean). Plug consumption here is driven by
occupancy and appliance use, which daily history cannot see; see ml/README.md.

The totals are bottom-up (sum of the per-plug forecasts), so a device forecast and
the total can never disagree. Their error band comes from backtesting that sum.

ml-analyst/src/energy.py duplicates `predict_day` for inference — keep them in step.
"""
from __future__ import annotations

from collections import defaultdict
from typing import cast

import numpy as np
import pandas as pd
import structlog

logger = structlog.get_logger()

METHODS = ("mean7", "median14", "mean28", "dow4")
# Minimum non-NaN days inside the window for a window method to answer at all.
_MIN_POINTS = {"mean7": 4, "median14": 7, "mean28": 14}
_FALLBACKS = ("mean28", "mean7")
_WINDOW_DAYS = {"mean7": 7, "median14": 14, "mean28": 28}

HORIZON_DAYS = 7
MIN_COMPLETE_DAYS = 14
MIN_BACKTEST_POINTS = 20


def _window(history: pd.Series, origin: pd.Timestamp, days: int) -> pd.Series:
    return history.loc[origin - pd.Timedelta(days=days - 1) : origin].dropna()


def _predict_one(
    history: pd.Series, origin: pd.Timestamp, target: pd.Timestamp, method: str
) -> float | None:
    if method == "dow4":
        same_weekday = [target - pd.Timedelta(days=7 * k) for k in range(1, 60)]
        vals = [
            history.get(d) for d in same_weekday if d <= origin and d in history.index
        ]
        vals = [float(v) for v in vals if v is not None and not np.isnan(v)][:4]
        return float(np.mean(vals)) if len(vals) >= 2 else None
    w = _window(history, origin, _WINDOW_DAYS[method])
    if len(w) < _MIN_POINTS[method]:
        return None
    return float(w.median() if method == "median14" else w.mean())


def predict_day(
    history: pd.Series, origin: pd.Timestamp, target: pd.Timestamp, method: str
) -> float | None:
    """kWh for local day `target`, using only complete days up to and including `origin`.

    `history` is daily kWh indexed by naive local midnight, NaN for incomplete days.
    Falls back to a longer window when the chosen method lacks data; None when no
    method has enough history.
    """
    for m in (method, *_FALLBACKS):
        p = _predict_one(history, origin, target, m)
        if p is not None:
            return max(p, 0.0)
    return None


def _backtest_device(history: pd.Series, origins: pd.DatetimeIndex) -> pd.DataFrame:
    rows: list[tuple[pd.Timestamp, int, str, float, float]] = []
    for origin in origins:
        for h in range(1, HORIZON_DAYS + 1):
            target = origin + pd.Timedelta(days=h)
            y = history.get(target)
            if y is None or np.isnan(y):
                continue
            for method in METHODS:
                # predict_day, not _predict_one: score each method with the same
                # fallback chain inference will run, so every method answers on the
                # same points and the error bands describe what gets published.
                p = predict_day(history, origin, target, method)
                if p is not None:
                    rows.append((origin, h, method, float(y), p))
    return pd.DataFrame(rows, columns=pd.Index(["origin", "h", "method", "y", "p"]))


def _residuals(bt: pd.DataFrame) -> np.ndarray:
    return bt["y"].to_numpy(dtype=np.float64) - bt["p"].to_numpy(dtype=np.float64)


def _quantiles(resid: np.ndarray) -> list[float] | None:
    """10th/90th percentile of (actual - forecast): the forecast's 80% range offsets."""
    if len(resid) < 5:
        return None
    return [float(np.quantile(resid, 0.1)), float(np.quantile(resid, 0.9))]


def _week_residuals(bt: pd.DataFrame) -> np.ndarray:
    """7-day-sum error, for origins where all seven target days were observed."""
    sums: dict[object, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for origin, y, p in zip(bt["origin"], bt["y"], bt["p"]):
        acc = sums[origin]
        acc[0] += y
        acc[1] += p
        acc[2] += 1
    return np.array([y - p for y, p, n in sums.values() if n == HORIZON_DAYS], dtype=np.float64)


def fit_forecasters(
    daily: pd.DataFrame,
    backtest_days: int,
    tz: str,
    version: str,
) -> dict:
    """Select a forecaster per device and derive error bands; returns the bundle entry.

    `daily` is daily_kwh()'s table: one column per device, NaN for incomplete days.
    """
    devices: dict[int, dict] = {}
    chosen_bt: dict[int, pd.DataFrame] = {}
    if daily.empty:
        return {"version": version, "tz": tz, "horizon_days": HORIZON_DAYS, "devices": {}, "total": None}

    first_day = cast(pd.Timestamp, daily.index.min())
    last_day = cast(pd.Timestamp, daily.index.max())
    daily = daily.reindex(pd.date_range(first_day, last_day, freq="D"))
    origins = pd.date_range(
        end=last_day - pd.Timedelta(days=1), periods=backtest_days, freq="D"
    )

    for column in daily.columns:
        device_id = int(column)
        series = cast(pd.Series, daily[column])
        history = series.loc[series.first_valid_index() :]
        complete = int(history.notna().sum())
        if complete < MIN_COMPLETE_DAYS:
            logger.warning("forecast_skipped_insufficient_history", device_id=device_id, complete_days=complete)
            continue

        bt = _backtest_device(history, origins)
        errors: dict[str, list[float]] = defaultdict(list)
        for m, y, p in zip(bt["method"], bt["y"], bt["p"]):
            errors[str(m)].append(abs(y - p))
        scores = {m: float(np.mean(v)) for m, v in errors.items() if len(v) >= MIN_BACKTEST_POINTS}
        method = min(scores, key=scores.__getitem__) if scores else "mean7"
        mine = cast(pd.DataFrame, bt.loc[bt["method"] == method])

        devices[device_id] = {
            "method": method,
            "backtest_mae": scores.get(method),
            "backtest_points": len(mine),
            "method_mae": {m: round(v, 4) for m, v in sorted(scores.items())},
            "resid_q_day": _quantiles(_residuals(mine)),
            "resid_q_week": _quantiles(_week_residuals(mine)),
            "complete_days": complete,
            "mean_kwh_day": float(history.mean()),
        }
        chosen_bt[device_id] = mine
        logger.info(
            "forecaster_selected",
            device_id=device_id,
            method=method,
            mae=scores.get(method),
            method_mae=devices[device_id]["method_mae"],
        )

    return {
        "version": version,
        "tz": tz,
        "horizon_days": HORIZON_DAYS,
        "backtest_days": backtest_days,
        "devices": devices,
        "total": _total_bands(chosen_bt),
    }


def _total_bands(chosen_bt: dict[int, pd.DataFrame]) -> dict | None:
    """Backtest the bottom-up total: only (origin, h) points every device observed."""
    if not chosen_bt:
        return None
    stacked = pd.concat([bt.assign(device_id=d) for d, bt in chosen_bt.items()], ignore_index=True)
    n_devices = len(chosen_bt)
    grouped = stacked.groupby(["origin", "h"]).agg(y=("y", "sum"), p=("p", "sum"), n=("device_id", "nunique"))
    tot = cast(pd.DataFrame, grouped.loc[grouped["n"] == n_devices]).reset_index()
    if tot.empty:
        return {"devices": sorted(chosen_bt), "backtest_mae": None, "resid_q_day": None, "resid_q_week": None}
    resid = _residuals(tot)
    return {
        "devices": sorted(chosen_bt),
        "backtest_mae": float(np.mean(np.abs(resid))),
        "backtest_points": len(tot),
        "resid_q_day": _quantiles(resid),
        "resid_q_week": _quantiles(_week_residuals(tot)),
    }
