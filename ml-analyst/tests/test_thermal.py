from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.thermal import (
    AcInterval,
    RoomInputs,
    ac_intervals,
    assess_room,
    day_window,
    describe,
    flag_intervals,
    grid,
    night_window,
    sample,
)

TZ = ZoneInfo("Europe/Bucharest")
DAY = date(2026, 11, 20)
START, END = day_window(DAY, TZ)  # 2026-11-19 06:00 → 2026-11-20 06:00 local
K = 0.03


def at(hhmm: str, day: date = DAY) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TZ)


def yesterday(hhmm: str) -> datetime:
    return at(hhmm, DAY - timedelta(days=1))


def simulate(
    k: float = K,
    t_out: float = 5.0,
    t0: float = 21.0,
    heat: Callable[[datetime], bool] = lambda t: False,
    leak: Callable[[datetime], float] = lambda t: 0.0,
    heat_rate: float = 1.5,
) -> list[tuple[datetime, float]]:
    """1-minute Newton cooling over the day window, emitted change-only at 0.1°C like a sensor.

    The thermostat tops the room back up to t0 at the start of the day, so the night starts warm.
    """
    t, temp, last = START, t0, None
    points: list[tuple[datetime, float]] = []
    while t < END:
        rounded = round(temp, 1)
        if rounded != last:
            points.append((t, rounded))
            last = rounded
        rate = -(k + leak(t)) * (temp - t_out) + (heat_rate if heat(t) else 0.0)
        temp += rate / 60
        t += timedelta(minutes=1)
    return points


OUTDOOR = [(START - timedelta(hours=1), 5.0)]


def flags(*runs: tuple[datetime, datetime]) -> list[tuple[datetime, bool]]:
    out: list[tuple[datetime, bool]] = [(START - timedelta(days=1), False)]
    for s, e in runs:
        out += [(s, True), (e, False)]
    return out


def steps(*changes: tuple[datetime, float]) -> list[tuple[datetime, float]]:
    return [(START - timedelta(days=1), 0.0), *changes]


def room(**kw) -> RoomInputs:
    kw.setdefault("temps", [simulate()])
    kw.setdefault("outdoor", OUTDOOR)
    return RoomInputs(room_name="Sufragerie", **kw)


def history(k: float | None = None, demand: float | None = None, n: int = 6) -> list[dict]:
    return [
        {
            "issued_for": (DAY - timedelta(days=i + 1)).isoformat(),
            "status": "ok" if k is not None else "insufficient",
            "k_per_h": k,
            "demand_index": demand,
        }
        for i in range(n)
    ]


# ── windows & sampling ──────────────────────────────────────────────────────


def test_windows_are_local_time():
    assert night_window(DAY, TZ) == (at("00:00"), at("06:00"))
    assert day_window(DAY, TZ) == (yesterday("06:00"), at("06:00"))


def test_sampling_is_last_value_carried_forward_not_report_weighted():
    """A sensor that reported 20°C once and then chattered at 10°C for ten minutes was at 20°C
    for almost the whole night — the value in force, not the number of rows, is what counts."""
    pts = [(at("00:00"), 20.0)] + [(at("05:50") + timedelta(minutes=i), 10.0) for i in range(10)]
    values = sample(pts, grid(at("00:00"), at("06:00")))
    assert (values[:-1] == 20.0).all()
    assert values[-1] == 10.0


def test_sampling_before_the_first_point_is_nan():
    values = sample([(at("01:00"), 1.0)], [at("00:50"), at("01:00")])
    assert values[0] != values[0] and values[1] == 1.0


def test_flag_intervals_clip_and_close_open_runs():
    pts = [(yesterday("05:00"), True), (yesterday("07:00"), False), (at("05:30"), True)]
    assert flag_intervals(pts, START, END) == [(START, yesterday("07:00")), (at("05:30"), END)]


def test_ac_intervals_pair_starts_and_stops_and_split_on_mode_change():
    events = [
        (yesterday("10:00"), "ac_started", "cool"),
        (yesterday("11:00"), "ac_settings_changed", "heat"),
        (yesterday("12:00"), "ac_stopped", "heat"),
        (yesterday("20:00"), "ac_started", "heat"),
    ]
    assert ac_intervals(events, END) == [
        AcInterval(yesterday("10:00"), yesterday("11:00"), "cool"),
        AcInterval(yesterday("11:00"), yesterday("12:00"), "heat"),
        AcInterval(yesterday("20:00"), END, "heat"),
    ]


# ── cooling rate ────────────────────────────────────────────────────────────


def test_undisturbed_night_recovers_the_cooling_rate():
    a = assess_room(room(), DAY, TZ, [])
    assert a.status == "ok"
    assert a.k_per_h == pytest.approx(K, rel=0.10)
    assert a.clean_hours == pytest.approx(6.0, abs=0.2)
    assert a.drop_c is not None and a.drop_c > 1.0  # well above the 0.5°C flag floor
    assert a.tau_h == pytest.approx(1 / K, rel=0.10)


def test_median_of_several_room_sensors_is_used():
    good = simulate()
    stuck = [(START - timedelta(hours=1), 30.0)]
    a = assess_room(room(temps=[good, simulate(), stuck]), DAY, TZ, [])
    assert a.k_per_h == pytest.approx(K, rel=0.10)


def test_heating_steps_and_their_tail_are_excluded():
    on = lambda t: at("01:00") <= t < at("02:00")
    temps = [simulate(heat=on)]
    heating = steps((at("01:00"), 1.0), (at("02:00"), 0.0))
    a = assess_room(room(temps=temps, heating=heating), DAY, TZ, [])
    assert a.k_per_h == pytest.approx(K, rel=0.10)
    # 35 step-pairs in the night; 1 h heating + 30 min tail masks 9 points, which breaks 10 pairs.
    assert a.clean_hours == pytest.approx(25 / 6)


def test_without_the_heating_series_the_same_night_would_be_wrong():
    """Proves the mask is doing the work: unmasked, the heater's input reads as a tighter room."""
    on = lambda t: at("01:00") <= t < at("02:00")
    a = assess_room(room(temps=[simulate(heat=on)]), DAY, TZ, [])
    assert a.k_per_h is not None and a.k_per_h < K * 0.5


def test_open_window_steps_are_excluded():
    open_ = lambda t: at("02:00") <= t < at("02:30")
    temps = [simulate(leak=lambda t: 1.0 if open_(t) else 0.0)]
    door = flags((at("02:00"), at("02:30")))
    a = assess_room(room(temps=temps, openings={"DOOR main": door}), DAY, TZ, [])
    assert a.k_per_h == pytest.approx(K, rel=0.15)


def test_ac_running_is_excluded():
    a = assess_room(
        room(ac=[AcInterval(at("00:00"), at("04:00"), "cool")]), DAY, TZ, []
    )
    assert a.status == "insufficient"
    assert "undisturbed" in (a.reason or "")


def test_small_indoor_outdoor_difference_is_insufficient():
    a = assess_room(room(temps=[simulate(t_out=19.0)], outdoor=[(START, 19.0)]), DAY, TZ, [])
    assert a.status == "insufficient"
    assert a.k_per_h is None


def test_no_temperatures_is_no_data():
    a = assess_room(room(temps=[]), DAY, TZ, [])
    assert a.status == "no_data"


# ── baseline flag ───────────────────────────────────────────────────────────


def test_cooling_faster_than_own_baseline_is_flagged():
    a = assess_room(room(), DAY, TZ, history(k=0.012))
    assert a.k_baseline == pytest.approx(0.012)
    assert a.flags == ["cooling_faster"]


def test_baseline_needs_enough_nights():
    a = assess_room(room(), DAY, TZ, history(k=0.012, n=4))
    assert a.k_baseline is None and a.flags == []


def test_identical_baseline_nights_still_need_a_real_rise():
    """MAD is 0 when every night measured the same; the relative floor keeps a 60% rise quiet."""
    a = assess_room(room(), DAY, TZ, history(k=0.019))
    assert a.flags == []


def test_a_drop_within_sensor_resolution_is_not_flagged():
    """k doubles, but the room fell only 0.3°C — three 0.1°C steps, inside quantization noise."""
    temps = [simulate(k=0.004, t_out=10.0, t0=22.0)]
    a = assess_room(room(temps=temps, outdoor=[(START, 10.0)]), DAY, TZ, history(k=0.0015))
    assert a.k_per_h is not None and a.k_per_h > 2 * 0.0015
    assert a.flags == []


def test_insufficient_nights_are_not_baseline():
    a = assess_room(room(), DAY, TZ, history(k=None))
    assert a.baseline_nights == 0


# ── events ──────────────────────────────────────────────────────────────────


def test_opening_while_heating_is_an_event():
    heating = steps((yesterday("18:00"), 1.0), (yesterday("20:00"), 0.0))
    door = flags((yesterday("19:00"), yesterday("19:12")))
    a = assess_room(room(heating=heating, openings={"DOOR kitchen": door}), DAY, TZ, [])
    assert [(e["type"], e["device"], e["minutes"]) for e in a.events] == [
        ("opening_while_heating", "DOOR kitchen", 12.0)
    ]
    assert a.events[0]["start"].startswith("2026-11-19T19:00")


def test_walking_through_a_door_while_heating_is_not_an_event():
    heating = steps((yesterday("18:00"), 1.0), (yesterday("20:00"), 0.0))
    door = flags((yesterday("19:00"), yesterday("19:01")))
    a = assess_room(room(heating=heating, openings={"DOOR main": door}), DAY, TZ, [])
    assert a.events == []


def test_long_opening_in_the_cold_without_heating_is_an_event():
    door = flags((yesterday("22:00"), yesterday("22:20")))
    a = assess_room(room(openings={"WINDOW living": door}), DAY, TZ, [])
    assert [e["type"] for e in a.events] == ["long_opening"]


def test_long_opening_on_a_mild_evening_is_not_an_event():
    door = flags((yesterday("22:00"), yesterday("23:30")))
    temps = [simulate(t_out=15.0, t0=24.0)]
    a = assess_room(room(temps=temps, outdoor=[(START, 15.0)], openings={"DOOR kitchen": door}), DAY, TZ, [])
    assert a.events == []


def test_tado_window_detection_is_always_an_event():
    a = assess_room(room(tado_window=flags((yesterday("08:00"), yesterday("08:05")))), DAY, TZ, [])
    assert [(e["type"], e["minutes"]) for e in a.events] == [("tado_window_open", 5.0)]


def test_ac_cooling_while_radiators_heat_is_an_event():
    heating = steps((yesterday("12:00"), 1.0), (yesterday("14:00"), 0.0))
    ac = [AcInterval(yesterday("13:00"), yesterday("15:00"), "cool")]
    a = assess_room(room(heating=heating, ac=ac), DAY, TZ, [])
    assert [(e["type"], e["minutes"]) for e in a.events] == [("ac_heating_conflict", 60.0)]


# ── heating demand ──────────────────────────────────────────────────────────


def test_demand_index_is_heating_hours_per_degree_hour():
    heating = steps((yesterday("06:00"), 1.0), (yesterday("12:00"), 0.0))
    target = steps((yesterday("06:00"), 21.0))
    a = assess_room(room(heating=heating, target_temp=target), DAY, TZ, [])
    assert a.heating_hours == pytest.approx(6.0)
    assert a.degree_hours == pytest.approx(16.0 * 24)
    assert a.demand_index == pytest.approx(6.0 / 384)


def test_zone_off_setpoint_does_not_count_as_demand():
    heating = steps()
    target = steps((yesterday("06:00"), 5.0))
    a = assess_room(room(heating=heating, target_temp=target), DAY, TZ, [])
    assert a.degree_hours == 0.0 and a.demand_index is None


def test_rising_demand_is_flagged():
    heating = steps((yesterday("06:00"), 1.0), (yesterday("18:00"), 0.0))  # 12 h
    target = steps((yesterday("06:00"), 21.0))
    a = assess_room(room(heating=heating, target_temp=target), DAY, TZ, history(demand=6 / 384))
    assert "heating_demand_up" in a.flags


def test_room_without_tado_has_no_demand():
    a = assess_room(room(), DAY, TZ, [])
    assert a.heating_hours is None and a.demand_index is None


# ── house-wide ──────────────────────────────────────────────────────────────


def test_cooling_faster_in_most_rooms_at_once_is_weather_not_rooms():
    from dataclasses import replace

    from src.thermal import suppress_house_wide

    a = assess_room(room(), DAY, TZ, history(k=0.012))
    quiet = assess_room(room(), DAY, TZ, history(k=0.03))
    rooms = [replace(a, room_name=n) for n in ("A", "B", "C")] + [replace(quiet, room_name="D")]
    out = suppress_house_wide(rooms)
    assert [x.flags for x in out] == [[], [], [], []]
    assert [x.house_wide for x in out] == [True, True, True, False]
    assert "whole flat" in describe(out[0])


def test_one_room_cooling_faster_is_kept():
    from dataclasses import replace

    from src.thermal import suppress_house_wide

    a = assess_room(room(), DAY, TZ, history(k=0.012))
    quiet = assess_room(room(), DAY, TZ, history(k=0.03))
    rooms = [a] + [replace(quiet, room_name=n) for n in ("B", "C", "D", "E")]
    assert suppress_house_wide(rooms)[0].flags == ["cooling_faster"]


# ── output ──────────────────────────────────────────────────────────────────


def test_quiet_room_is_not_notable_and_describes_itself():
    a = assess_room(room(), DAY, TZ, history(k=0.03))
    assert not a.notable
    text = describe(a)
    assert text.startswith("Sufragerie: overnight heat loss 0.0")
    assert "usual 0.030/h" in text


def test_metadata_is_json_ready():
    import json

    door = flags((yesterday("22:00"), yesterday("22:20")))
    a = assess_room(room(openings={"WINDOW living": door}), DAY, TZ, history(k=0.012))
    meta = json.loads(json.dumps(a.to_metadata()))
    assert meta["issued_for"] == "2026-11-20"
    assert meta["flags"] == ["cooling_faster"]
    assert meta["events"][0]["type"] == "long_opening"
    assert "1× open a long time in the cold (20 min)" in describe(a)
