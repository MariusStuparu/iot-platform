from __future__ import annotations

from datetime import date, timedelta

from src.battery import describe, forecast_battery

TODAY = date(2026, 10, 4)


def _series(levels: list[float], end: date = TODAY - timedelta(days=1)) -> tuple[list[date], list[float]]:
    """Consecutive daily levels ending on `end` (yesterday by default)."""
    start = end - timedelta(days=len(levels) - 1)
    return [start + timedelta(days=i) for i in range(len(levels))], levels


def _steps(points: list[tuple[str, float]], end: date = TODAY - timedelta(days=1)) -> tuple[list[date], list[float]]:
    """Expand change points (date, level) into one reading per day, like the daily HC3 poll."""
    changes = [(date.fromisoformat(d), lvl) for d, lvl in points]
    days, levels = [], []
    day, i = changes[0][0], 0
    while day <= end:
        while i + 1 < len(changes) and changes[i + 1][0] <= day:
            i += 1
        days.append(day)
        levels.append(changes[i][1])
        day += timedelta(days=1)
    return days, levels


def test_steady_drain_projects_to_the_replace_threshold():
    days, levels = _series([80 - 0.5 * i for i in range(60)])  # 80 → 50.5
    f = forecast_battery(1, days, levels, TODAY)
    assert f is not None and f.slope_per_day is not None
    assert abs(f.slope_per_day + 0.5) < 0.01
    # 50.5% → 10% at 0.5%/day ≈ 81 days, counted from today
    assert f.days_remaining is not None and 78 <= f.days_remaining <= 82
    assert f.replace_by == TODAY + timedelta(days=round(f.days_remaining))


def test_stuck_at_full_has_no_forecast():
    days, levels = _series([100.0] * 90)
    f = forecast_battery(1, days, levels, TODAY)
    assert f is not None
    assert f.slope_per_day is None and f.days_remaining is None and f.replace_by is None
    assert f.level == 100.0


def test_one_coarse_step_after_a_long_plateau_is_not_urgent():
    # DOOR main: 81% for ~200 days, one 4-point step a week ago. The old
    # drain-day average read this as 4%/day; the battery is fine for a long time.
    days, levels = _steps([("2026-03-05", 81.0), ("2026-09-27", 77.0)])
    f = forecast_battery(67, days, levels, TODAY)
    assert f is not None
    assert f.days_remaining is None or f.days_remaining > 365


def test_motion_kitchen_real_series_is_weeks_not_days():
    # Change points from batteries_drain, device 47. The old method said
    # "4.00%/day, replace by 2026-10-13".
    days, levels = _steps([
        ("2026-03-05", 100), ("2026-05-23", 96), ("2026-06-06", 94), ("2026-06-07", 92),
        ("2026-06-19", 88), ("2026-07-04", 85), ("2026-07-19", 81), ("2026-07-25", 77),
        ("2026-08-07", 74), ("2026-08-15", 70), ("2026-08-22", 66), ("2026-08-30", 57),
        ("2026-08-31", 55), ("2026-09-10", 51), ("2026-09-16", 48), ("2026-09-23", 46),
        ("2026-09-24", 44), ("2026-09-26", 40), ("2026-09-30", 37), ("2026-10-03", 35),
    ])
    f = forecast_battery(47, days, levels, TODAY)
    assert f is not None and f.slope_per_day is not None
    # 48 → 35 over its last two weeks: ~1%/day is real, the old 4%/day was not.
    assert -1.5 < f.slope_per_day < -0.3
    assert f.days_remaining is not None and 15 <= f.days_remaining <= 70


def test_replacement_starts_a_new_segment():
    drained = [60 - 2 * i for i in range(28)]  # 60 → 6
    fresh = [100.0] * 30
    days, levels = _series(drained + fresh)
    f = forecast_battery(32, days, levels, TODAY)
    assert f is not None
    assert f.segment_start == days[len(drained)]
    assert f.slope_per_day is None  # the new battery has not moved yet


def test_too_short_a_segment_has_no_forecast():
    days, levels = _series([90 - i for i in range(10)])
    f = forecast_battery(1, days, levels, TODAY)
    assert f is not None and f.slope_per_day is None and f.days_remaining is None


def test_charging_device_has_no_forecast():
    # WS90 is solar-charged: a rising trend must not produce a date.
    days, levels = _series([50 + 0.3 * i for i in range(40)])
    f = forecast_battery(90008, days, levels, TODAY)
    assert f is not None and f.slope_per_day is None


def test_already_below_threshold_is_due_today():
    days, levels = _series([30 - i for i in range(25)])  # 30 → 6
    f = forecast_battery(1, days, levels, TODAY)
    assert f is not None and f.days_remaining == 0 and f.replace_by == TODAY


def test_old_points_beyond_the_window_are_ignored():
    # 200 flat days then 60 days of steady drain: the flat history must not dilute the slope.
    days, levels = _series([95.0] * 200 + [95 - 0.5 * i for i in range(60)])
    f = forecast_battery(1, days, levels, TODAY)
    assert f is not None and f.slope_per_day is not None
    assert f.slope_per_day < -0.35


def test_empty_series_returns_none():
    assert forecast_battery(1, [], [], TODAY) is None


def test_describe_states_level_rate_and_date():
    days, levels = _series([80 - 0.5 * i for i in range(60)])
    f = forecast_battery(1, days, levels, TODAY)
    assert f is not None
    text = describe(f, "MOTION kitchen", "Bucatarie")
    assert "MOTION kitchen (Bucatarie)" in text
    assert "%/day" in text and f"replace by {f.replace_by.isoformat()}" in text


def test_describe_no_measurable_drain():
    days, levels = _series([100.0] * 90)
    f = forecast_battery(1, days, levels, TODAY)
    assert f is not None
    assert "no measurable drain" in describe(f, "TEMP hallway", "Hol intrare")


# MOTION living (device 32), May 2026: ~90% for two months, then 88 → 2 in five weeks.
# It reached 10% on 2026-06-05.
_LIVING_MAY = [
    ("2026-03-05", 92), ("2026-05-02", 88), ("2026-05-05", 86), ("2026-05-06", 85),
    ("2026-05-07", 81), ("2026-05-09", 77), ("2026-05-10", 76), ("2026-05-11", 74),
    ("2026-05-13", 70), ("2026-05-15", 66), ("2026-05-16", 64), ("2026-05-17", 62),
    ("2026-05-18", 59), ("2026-05-20", 55), ("2026-05-21", 51), ("2026-05-22", 50),
    ("2026-05-23", 48), ("2026-05-24", 44), ("2026-05-25", 42), ("2026-05-26", 40),
]


def test_recent_fit_catches_a_discharge_cliff():
    cut = date(2026, 5, 20)
    days, levels = _steps(_LIVING_MAY, end=cut - timedelta(days=1))
    f = forecast_battery(32, days, levels, cut)
    assert f is not None and f.method == "recent" and f.replace_by is not None
    # The trend fit alone said 2026-08-23. Within ~10 days of the real date is the bar.
    assert f.replace_by <= date(2026, 6, 15)


def test_single_step_does_not_switch_to_recent():
    days, levels = _steps([("2026-03-05", 81.0), ("2026-09-27", 77.0)])
    f = forecast_battery(67, days, levels, TODAY)
    assert f is not None and f.method != "recent"


async def test_run_battery_forecast_writes_once_per_device(monkeypatch):
    from datetime import datetime, timezone

    import src.inference as inference
    from src.db import BatteryLevelPoint

    days, levels = _series([80 - 0.5 * i for i in range(60)])
    series = [BatteryLevelPoint(d, 47, "MOTION kitchen", "Bucatarie", lvl) for d, lvl in zip(days, levels)]
    series += [BatteryLevelPoint(d, 67, "DOOR main", "Hol intrare", 81.0) for d in days]
    written: list[dict] = []

    async def fake_levels(conn, days):
        return series

    async def fake_issued(conn, issued_for):
        return {67}  # already written today — must not be duplicated

    async def fake_insert(conn, *, fact_type, description, metadata, device_id=None):
        written.append({"fact_type": fact_type, "device_id": device_id, "metadata": metadata,
                        "description": description})

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 4, 6, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(inference, "fetch_battery_levels", fake_levels)
    monkeypatch.setattr(inference, "fetch_issued_battery_forecasts", fake_issued)
    monkeypatch.setattr(inference, "insert_fact", fake_insert)
    monkeypatch.setattr(inference, "datetime", _Clock)

    await inference.run_battery_forecast(object())

    assert [w["device_id"] for w in written] == [47]
    meta = written[0]["metadata"]
    assert written[0]["fact_type"] == "ml_forecast_battery"
    assert meta["issued_for"] == "2026-10-04" and meta["replace_by"] is not None
    assert meta["drain_per_day"] > 0
    assert written[0]["description"].startswith("MOTION kitchen (Bucatarie)")


async def test_run_battery_forecast_waits_for_its_hour(monkeypatch):
    from datetime import datetime, timezone

    import src.inference as inference

    called = False

    async def fake_issued(conn, issued_for):
        nonlocal called
        called = True
        return set()

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 4, 4, 59, tzinfo=timezone.utc)

    monkeypatch.setattr(inference, "fetch_issued_battery_forecasts", fake_issued)
    monkeypatch.setattr(inference, "datetime", _Clock)
    await inference.run_battery_forecast(object())
    assert not called
