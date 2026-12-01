from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.db import AcFact, ThermalReading
from src.inference import build_thermal_inputs

T0 = datetime(2026, 11, 19, 4, 0, tzinfo=timezone.utc)
END = T0 + timedelta(days=1)


def r(minutes, device_id, name, dtype, room, prop="value", num=None, text=None):
    return ThermalReading(T0 + timedelta(minutes=minutes), device_id, name, dtype, room, prop, num, text)


READINGS = [
    r(0, 90001, "TEMP WS90 Temperature", "TEMP", "Exterior", num=5.0),
    r(0, 33, "TEMP living", "TEMP", "Sufragerie", num=22.0),
    r(0, 110, "TEMP midea", "TEMP", "Sufragerie", num=24.0),
    r(0, 213, "TEMP living tado", "TEMP", "Sufragerie", num=21.8),
    r(5, 200, "TEMP hallway", "TEMP", "Hol intrare", num=21.0),
    r(10, 67, "DOOR main", "DOOR", "Hol intrare", text="true"),
    r(12, 67, "DOOR main", "DOOR", "Hol intrare", text="false"),
    r(0, 215, "THERMO living setpoint", "THERMO", "Sufragerie", "heating", num=1.0),
    r(0, 215, "THERMO living setpoint", "THERMO", "Sufragerie", "target_temp", num=21.0),
    r(0, 215, "THERMO living setpoint", "THERMO", "Sufragerie", "window_open", text="false"),
    r(30, 215, "THERMO living setpoint", "THERMO", "Sufragerie", "window_open", text="true"),
    # A Tado zone in a room without an indoor TEMP sensor produces no room.
    r(0, 299, "THERMO attic setpoint", "THERMO", "Pod", "heating", num=0.0),
]
AC = [
    AcFact(T0 + timedelta(hours=1), "ac_started", "heat", "Sufragerie"),
    AcFact(T0 + timedelta(hours=2), "ac_stopped", "heat", "Sufragerie"),
]


def _rooms():
    return {x.room_name: x for x in build_thermal_inputs(READINGS, AC, 90001, {110}, END)}


def test_one_room_per_indoor_temperature_room():
    assert set(_rooms()) == {"Sufragerie", "Hol intrare"}


def test_outdoor_is_shared_and_excluded_sensors_dropped():
    living = _rooms()["Sufragerie"]
    assert living.outdoor == [(T0, 5.0)]
    assert sorted(s[0][1] for s in living.temps) == [21.8, 22.0]  # not the A/C intake's 24.0


def test_doors_and_tado_state_land_in_their_room():
    rooms = _rooms()
    assert rooms["Hol intrare"].openings == {
        "DOOR main": [(T0 + timedelta(minutes=10), True), (T0 + timedelta(minutes=12), False)]
    }
    living = rooms["Sufragerie"]
    assert living.heating == [(T0, 1.0)]
    assert living.target_temp == [(T0, 21.0)]
    assert living.tado_window == [(T0, False), (T0 + timedelta(minutes=30), True)]
    assert rooms["Hol intrare"].heating == []


def test_ac_facts_become_intervals_in_their_room():
    living = _rooms()["Sufragerie"]
    assert [(a.start, a.end, a.mode) for a in living.ac] == [
        (T0 + timedelta(hours=1), T0 + timedelta(hours=2), "heat")
    ]
    assert _rooms()["Hol intrare"].ac == []
