from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.forecast import fit_forecasters, predict_day

DAY = pd.Timedelta(days=1)


def _series(values: list[float], start: str = "2026-06-01") -> pd.Series:
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq="D"), dtype="float64")


def test_predict_day_never_looks_past_the_origin() -> None:
    s = _series([1.0] * 10 + [100.0] * 5)
    origin = s.index[9]
    assert predict_day(s, origin, origin + DAY, "mean7") == pytest.approx(1.0)


def test_predict_day_dow4_averages_the_same_weekday() -> None:
    # Mondays 5 kWh, every other day 1 kWh.
    idx = pd.date_range("2026-06-01", periods=35, freq="D")  # 2026-06-01 is a Monday
    s = pd.Series([5.0 if d.weekday() == 0 else 1.0 for d in idx], index=idx)
    origin = idx[-1]
    next_monday = origin + pd.Timedelta(days=(7 - origin.weekday()) % 7 or 7)
    assert predict_day(s, origin, next_monday, "dow4") == pytest.approx(5.0)


def test_predict_day_falls_back_when_the_window_is_too_sparse() -> None:
    s = _series([2.0] * 20 + [np.nan] * 7)
    origin = s.index[-1]
    # mean7 has no complete day in its window → falls back to mean28.
    assert predict_day(s, origin, origin + DAY, "mean7") == pytest.approx(2.0)


def test_predict_day_returns_none_without_history() -> None:
    s = _series([1.0, 2.0])
    assert predict_day(s, s.index[-1], s.index[-1] + DAY, "mean7") is None


def test_fit_forecasters_prefers_dow4_on_a_weekly_pattern() -> None:
    idx = pd.date_range("2026-05-01", periods=120, freq="D")
    rng = np.random.default_rng(0)
    weekly = [6.0 if d.weekday() >= 5 else 1.0 for d in idx]
    flat = 2.0 + rng.normal(0, 0.05, len(idx))
    daily = pd.DataFrame({185: weekly, 181: flat}, index=idx)

    bundle = fit_forecasters(daily, backtest_days=35, tz="Europe/Bucharest", version="t")

    assert bundle["devices"][185]["method"] == "dow4"
    assert bundle["devices"][185]["backtest_mae"] == pytest.approx(0.0)
    assert bundle["devices"][181]["backtest_mae"] < 0.1
    assert bundle["total"]["devices"] == [181, 185]
    lo, hi = bundle["devices"][181]["resid_q_week"]
    assert lo <= 0 <= hi


def test_fit_forecasters_skips_a_plug_with_too_little_history() -> None:
    idx = pd.date_range("2026-05-01", periods=60, freq="D")
    daily = pd.DataFrame({181: 2.0, 210: np.nan}, index=idx)
    daily.loc[idx[-10:], 210] = 0.4
    bundle = fit_forecasters(daily, backtest_days=35, tz="Europe/Bucharest", version="t")
    assert 181 in bundle["devices"]
    assert 210 not in bundle["devices"]
