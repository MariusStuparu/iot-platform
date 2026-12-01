"""Plug power series + daily forecasts — the inference half of ml/ml/energy.py and
ml/ml/forecast.py.

The gap-fill and the forecasting methods are DUPLICATED from the training package
(no shared library between services, by design). A model trained on one series
definition and scored on another silently mis-scores, so keep them in step:

  gapfill_watts / daily_kwh  ↔  ml/ml/energy.py
  predict_day                ↔  ml/ml/forecast.py

Why the gap-fill exists at all: plug readings are ingested ON CHANGE ONLY, so an hour
with no row means "power unchanged", not zero — see ml/ml/energy.py for the rules.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import cast

import numpy as np
import pandas as pd

CARRY_FORWARD_CAP_HOURS = 24
IDLE_WATTS = 5.0
MAX_UNKNOWN_HOURS_PER_DAY = 2

HOURLY_COLUMNS = ["hour", "device_id", "avg_power", "last_power"]

_FALLBACKS = ("mean28", "mean7")
_WINDOW_DAYS = {"mean7": 7, "median14": 14, "mean28": 28}
_MIN_POINTS = {"mean7": 4, "median14": 7, "mean28": 14}


def gapfill_watts(hourly: pd.DataFrame, end: datetime) -> pd.DataFrame:
    """Every hour from each device's first row up to (excluding) `end`.

    Columns `device_id, hour, watts, reported`; `watts` is NaN when unknown.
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
    """kWh per device per local day; NaN for a day with too many unknown hours."""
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
    w = history.loc[origin - pd.Timedelta(days=_WINDOW_DAYS[method] - 1) : origin].dropna()
    if len(w) < _MIN_POINTS[method]:
        return None
    return float(w.median() if method == "median14" else w.mean())


def predict_day(
    history: pd.Series, origin: pd.Timestamp, target: pd.Timestamp, method: str
) -> float | None:
    """kWh for local day `target` from complete days up to and including `origin`."""
    for m in (method, *_FALLBACKS):
        p = _predict_one(history, origin, target, m)
        if p is not None:
            return max(p, 0.0)
    return None


@dataclass(frozen=True, slots=True)
class EnergyForecast:
    """One forecast — a plug, or the metered total when `device_id` is None."""

    device_id: int | None
    issued_for: date
    method: str
    days: list[tuple[date, float]]
    week_kwh: float
    week_range: tuple[float, float] | None
    month: date  # first day of the projected month
    month_to_date_kwh: float
    month_to_date_unknown_hours: int
    month_projection_kwh: float
    backtest_mae: float | None


def _week_range(point: float, q: list[float] | None) -> tuple[float, float] | None:
    """point + the backtest's 10th/90th percentile of (actual - forecast).

    Widened to contain the point itself: when a method was biased over the backtest
    both percentiles share a sign, and a range that excludes its own forecast reads
    as a bug rather than as "this plug tends to run above its forecast".
    """
    if not q:
        return None
    lo, hi = max(point + q[0], 0.0), max(point + q[1], 0.0)
    return min(lo, point), max(hi, point)


def month_to_date(watts: pd.DataFrame, month_start: date, tz: str) -> dict[int, tuple[float, int]]:
    """Measured kWh and unknown-hour count per device since `month_start` (local)."""
    local_day = watts["hour"].dt.tz_convert(tz).dt.date
    mtd = watts[local_day >= month_start]
    out: dict[int, tuple[float, int]] = {}
    for device_id, g in mtd.groupby("device_id"):
        w = cast(pd.DataFrame, g)["watts"].to_numpy(dtype=np.float64)
        out[int(device_id)] = (  # pyright: ignore[reportArgumentType]
            float(np.nansum(w)) / 1000.0,
            int(np.isnan(w).sum()),
        )
    return out


def build_forecasts(
    watts: pd.DataFrame,
    issue_day: date,
    config: dict,
) -> list[EnergyForecast]:
    """Per-plug forecasts for the bundle's devices, then the bottom-up total.

    `watts` must end at the local midnight that starts `issue_day`, so the day before
    (the forecast origin) is complete. The month projected is `issue_day`'s month:
    measured energy so far plus a forecast for every remaining day, `issue_day`
    included — on the 1st that is a whole-month forecast.
    """
    tz: str = config["tz"]
    horizon: int = config.get("horizon_days", 7)
    daily = daily_kwh(watts, tz)
    if daily.empty:
        return []
    origin = cast(pd.Timestamp, pd.Timestamp(issue_day) - pd.Timedelta(days=1))
    daily = daily.reindex(pd.date_range(daily.index.min(), origin, freq="D"))

    month_start = issue_day.replace(day=1)
    month_end = issue_day.replace(day=calendar.monthrange(issue_day.year, issue_day.month)[1])
    remaining = pd.date_range(pd.Timestamp(issue_day), pd.Timestamp(month_end), freq="D")
    week = pd.date_range(pd.Timestamp(issue_day), periods=horizon, freq="D")
    mtd = month_to_date(watts, month_start, tz)

    forecasts: list[EnergyForecast] = []
    for device_id, cfg in config["devices"].items():
        if device_id not in daily.columns:
            continue
        history = cast(pd.Series, daily[device_id])
        method = cfg["method"]
        targets = remaining.union(week)
        preds = {t: predict_day(history, origin, t, method) for t in targets}
        if any(p is None for p in preds.values()):
            continue
        p: dict[pd.Timestamp, float] = {t: float(v) for t, v in preds.items() if v is not None}
        week_kwh = sum(p[t] for t in week)
        mtd_kwh, mtd_unknown = mtd.get(device_id, (0.0, 0))
        forecasts.append(
            EnergyForecast(
                device_id=device_id,
                issued_for=issue_day,
                method=method,
                days=[(t.date(), p[t]) for t in week],
                week_kwh=week_kwh,
                week_range=_week_range(week_kwh, cfg.get("resid_q_week")),
                month=month_start,
                month_to_date_kwh=mtd_kwh,
                month_to_date_unknown_hours=mtd_unknown,
                month_projection_kwh=mtd_kwh + sum(p[t] for t in remaining),
                backtest_mae=cfg.get("backtest_mae"),
            )
        )

    if forecasts:
        total_cfg = config.get("total") or {}
        # The total's error band was backtested over exactly the bundle's device set;
        # if a plug dropped out today it no longer describes this sum.
        same_set = sorted(f.device_id for f in forecasts if f.device_id is not None) == sorted(
            total_cfg.get("devices", [])
        )
        week_kwh = sum(f.week_kwh for f in forecasts)
        forecasts.append(
            EnergyForecast(
                device_id=None,
                issued_for=issue_day,
                method="sum",
                days=[
                    (d, sum(f.days[i][1] for f in forecasts))
                    for i, d in enumerate(t.date() for t in week)
                ],
                week_kwh=week_kwh,
                week_range=_week_range(week_kwh, total_cfg.get("resid_q_week")) if same_set else None,
                month=month_start,
                month_to_date_kwh=sum(f.month_to_date_kwh for f in forecasts),
                month_to_date_unknown_hours=sum(f.month_to_date_unknown_hours for f in forecasts),
                month_projection_kwh=sum(f.month_projection_kwh for f in forecasts),
                backtest_mae=total_cfg.get("backtest_mae") if same_set else None,
            )
        )
    return forecasts


def describe(forecast: EnergyForecast, name: str) -> str:
    """One sentence for `facts.description` — the mailer and LLM read it verbatim."""
    rng = ""
    if forecast.week_range:
        lo, hi = forecast.week_range
        rng = f" (80% range {lo:.1f}–{hi:.1f})"
    month_name = forecast.month.strftime("%B")
    if forecast.month_to_date_kwh > 0:
        month = (
            f"{month_name} on track for ~{forecast.month_projection_kwh:.0f} kWh "
            f"({forecast.month_to_date_kwh:.1f} so far)"
        )
    else:
        month = f"{month_name} projected at ~{forecast.month_projection_kwh:.0f} kWh"
    return (
        f"{name}: ~{forecast.week_kwh:.1f} kWh expected over the next {len(forecast.days)} days"
        f"{rng}; {month}."
    )
