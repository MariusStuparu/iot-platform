"""Battery replacement forecasts: a weighted linear fit of level over time, per device.

Why a regression and not the old drain rate or anomaly model: batteries are polled about
once a day and report in coarse steps (2-4 points), so `batteries_drain.daily_drain`
(MAX - MIN *within* one day) is 0 on almost every day and a whole step on the rest.
Averaging only the non-zero days — what llm-analyst and the mailer used to do — inflated
the rate several times over (MOTION kitchen: "4%/day" for a real ~0.5%/day), and an
IsolationForest over those numbers flagged a flat battery as anomalous every hour. A line
fitted through the level series itself uses every day, including the quiet ones.

Shape choices, all visible in the real series:
- A rise of REPLACEMENT_JUMP or more is a new battery; only the current one is fitted.
- Discharge is not linear (MOTION living sat at ~90% for two months, then fell 88 → 2 in
  five weeks). The main fit is weighted by recency (HALF_LIFE_DAYS) and capped at
  WINDOW_DAYS, which keeps a slow drainer's history but still lags a knee by weeks — so a
  second, unweighted fit over the last RECENT_DAYS wins whenever it is steeper *and* rests
  on at least RECENT_MIN_LEVELS distinct levels. Backtested on that cliff: at 59% the trend
  alone said 08-23, the recent fit 06-14; it actually reached 10% on 06-05. The level gate
  keeps one coarse step (DOOR main: 81 → 77 after 200 flat days) from reading as a cliff.
- The target is REPLACE_AT, not 0: most sensors misbehave before they are fully empty.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

REPLACE_AT = 10.0
REPLACEMENT_JUMP = 10.0
WINDOW_DAYS = 120
HALF_LIFE_DAYS = 21.0
MIN_SEGMENT_DAYS = 14
RECENT_DAYS = 14
RECENT_MIN_LEVELS = 3
# Flatter than this is "no measurable drain": at 0.01%/day a full battery lasts 25 years,
# so any date it produced would be noise from one coarse step.
MIN_DRAIN_PER_DAY = 0.01


@dataclass(frozen=True, slots=True)
class BatteryForecast:
    device_id: int
    level: float  # latest reported level, %
    last_reading: date
    segment_start: date  # first day of the current battery
    points: int  # daily points in the fit
    slope_per_day: float | None  # negative = draining; None = no measurable drain
    method: str | None  # "trend" (weighted, whole battery) or "recent" (last RECENT_DAYS)
    days_remaining: float | None  # until REPLACE_AT, counted from `today`
    replace_by: date | None


def _segment_start(levels: list[float]) -> int:
    """Index of the first reading of the current battery."""
    start = 0
    for i in range(1, len(levels)):
        if levels[i] - levels[i - 1] >= REPLACEMENT_JUMP:
            start = i
    return start


def forecast_battery(
    device_id: int,
    days: list[date],
    levels: list[float],
    today: date,
) -> BatteryForecast | None:
    """Fit the current battery's level series; None only when there is no data at all.

    `days`/`levels` are one point per day (batteries_drain.avg_value), ascending.
    """
    if not days:
        return None

    start = _segment_start(levels)
    seg_days, seg_levels = days[start:], levels[start:]
    window_start = seg_days[-1] - timedelta(days=WINDOW_DAYS)
    fit = [(d, lvl) for d, lvl in zip(seg_days, seg_levels) if d > window_start]

    level, last = seg_levels[-1], seg_days[-1]
    no_forecast = BatteryForecast(
        device_id=device_id,
        level=level,
        last_reading=last,
        segment_start=seg_days[0],
        points=len(fit),
        slope_per_day=None,
        method=None,
        days_remaining=None,
        replace_by=None,
    )
    span = (fit[-1][0] - fit[0][0]).days
    if span < MIN_SEGMENT_DAYS or len({lvl for _, lvl in fit}) < 2:
        return no_forecast

    x = np.array([(d - last).days for d, _ in fit], dtype=np.float64)  # <= 0
    y = np.array([lvl for _, lvl in fit], dtype=np.float64)
    weights = 0.5 ** (-x / HALF_LIFE_DAYS)
    # polyfit weights multiply residuals, so pass sqrt for a weighted least squares.
    slope = float(np.polyfit(x, y, 1, w=np.sqrt(weights))[0])
    method = "trend"
    recent = [(xi, yi) for xi, yi in zip(x, y) if xi > -RECENT_DAYS]
    if len({round(yi) for _, yi in recent}) >= RECENT_MIN_LEVELS:
        recent_slope = float(np.polyfit([p[0] for p in recent], [p[1] for p in recent], 1)[0])
        if recent_slope < slope:
            slope, method = recent_slope, "recent"
    if slope > -MIN_DRAIN_PER_DAY:
        return no_forecast

    # From the latest *reported* level, not the fitted one: the device's own number is what
    # the homeowner sees, and on step data the line can sit a few points either side of it.
    elapsed = (today - last).days
    remaining = max(0.0, (level - REPLACE_AT) / -slope - elapsed)
    return BatteryForecast(
        device_id=device_id,
        level=level,
        last_reading=last,
        segment_start=seg_days[0],
        points=len(fit),
        slope_per_day=slope,
        method=method,
        days_remaining=remaining,
        replace_by=today + timedelta(days=round(remaining)),
    )


def describe(f: BatteryForecast, device_name: str, room_name: str | None) -> str:
    where = f"{device_name} ({room_name})" if room_name else device_name
    if f.slope_per_day is None or f.replace_by is None:
        return f"{where}: battery {f.level:.0f}%, no measurable drain"
    return (
        f"{where}: battery {f.level:.0f}%, draining {-f.slope_per_day:.2f}%/day, "
        f"replace by {f.replace_by.isoformat()} (~{f.days_remaining:.0f} days to {REPLACE_AT:.0f}%)"
    )
