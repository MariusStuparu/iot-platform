import json

import pytest
from pydantic import ValidationError

from src.config import Settings
from src.models import DeviceType, normalize_tado_zones
from src.mqtt_client import changed_readings


SUFRAGERIE = {"zone_id": 1, "device_id": 215, "name": "living", "room_id": 219, "room_name": "Sufragerie"}
PARINTI = {"zone_id": 2, "device_id": 224, "name": "parents", "room_name": "Dormitor Parinti"}

# Trimmed from a live `GET /zones` on tado-local 1.1.1 (2026-10-14).
ZONES_PAYLOAD = {
    "homes": [{"id": 1398047, "name": "Home"}],
    "zones": [
        {
            "zone_id": 1,
            "name": "Sufragerie",
            "window_open_time": None,
            "state": {"cur_temp_c": 22.7, "hum_perc": 48.7, "target_temp_c": 16.0,
                      "mode": 0, "cur_heating": 0, "window_open": False},
        },
        {
            "zone_id": 2,
            "name": "Dormitor parinti",
            "state": {"cur_temp_c": 22.5, "hum_perc": 50.1, "target_temp_c": 21.0,
                      "mode": 1, "cur_heating": 1, "window_open": True},
        },
        {
            "zone_id": 3,
            "name": "Dormitor copii",
            "state": {"cur_temp_c": 20.4, "target_temp_c": 5.0, "mode": 0,
                      "cur_heating": 0, "window_open": False},
        },
    ],
    "count": 3,
}


def _zones(*entries):
    return Settings(TADO_ZONES=json.dumps(list(entries))).get_tado_zones()


# ── config ──────────────────────────────────────────────────────────────────

def test_default_is_no_zones_and_poller_disabled():
    s = Settings()
    assert s.get_tado_zones() == []
    assert s.tado_local_url == ""


def test_zone_parses():
    zone = _zones(SUFRAGERIE)[0]
    assert (zone.zone_id, zone.device_id, zone.name) == (1, 215, "living")
    assert (zone.room_id, zone.room_name) == (219, "Sufragerie")


def test_unknown_key_is_rejected():
    with pytest.raises(ValidationError, match="unknown key"):
        _zones(dict(SUFRAGERIE, devce_id=1))


def test_missing_required_key_is_rejected():
    entry = dict(SUFRAGERIE)
    del entry["device_id"]
    with pytest.raises(ValidationError, match="missing required key"):
        _zones(entry)


def test_duplicate_zone_id_is_rejected():
    with pytest.raises(ValidationError, match="zone_id"):
        _zones(SUFRAGERIE, dict(PARINTI, zone_id=1))


def test_duplicate_device_id_is_rejected():
    with pytest.raises(ValidationError, match="device id"):
        _zones(SUFRAGERIE, dict(PARINTI, device_id=215))


# ── device types ────────────────────────────────────────────────────────────

def test_thermo_and_window_are_real_device_types():
    assert DeviceType("THERMO") is DeviceType.THERMO
    assert DeviceType("WINDOW") is DeviceType.WINDOW


# ── normalization ───────────────────────────────────────────────────────────

def test_mapped_zones_become_four_readings_each():
    readings = normalize_tado_zones(ZONES_PAYLOAD, _zones(SUFRAGERIE, PARINTI))
    got = {(r.device_id, r.property): (r.value_num, r.value_text, r.unit) for r in readings}
    assert got == {
        (215, "heating"): (0.0, None, None),
        (215, "target_temp"): (16.0, None, "°C"),
        (215, "mode"): (0.0, None, None),
        (215, "window_open"): (None, "false", None),
        (224, "heating"): (1.0, None, None),
        (224, "target_temp"): (21.0, None, "°C"),
        (224, "mode"): (1.0, None, None),
        (224, "window_open"): (None, "true", None),
    }


def test_readings_carry_the_configured_device_identity():
    r = normalize_tado_zones(ZONES_PAYLOAD, _zones(SUFRAGERIE))[0]
    assert r.device_name == "THERMO living setpoint"
    assert r.device_type is DeviceType.THERMO
    assert (r.room_id, r.room_name) == (219, "Sufragerie")


def test_unmapped_zone_is_skipped():
    readings = normalize_tado_zones(ZONES_PAYLOAD, _zones(SUFRAGERIE))
    assert {r.device_id for r in readings} == {215}


def test_missing_state_fields_are_skipped_not_invented():
    payload = {"zones": [{"zone_id": 1, "state": {"cur_heating": 1}}]}
    readings = normalize_tado_zones(payload, _zones(SUFRAGERIE))
    assert [(r.property, r.value_num) for r in readings] == [("heating", 1.0)]


def test_repeated_poll_writes_only_changes():
    zones = _zones(SUFRAGERIE, PARINTI)
    cache: dict = {}
    assert len(changed_readings(normalize_tado_zones(ZONES_PAYLOAD, zones), cache)) == 8
    assert changed_readings(normalize_tado_zones(ZONES_PAYLOAD, zones), cache) == []

    heated = json.loads(json.dumps(ZONES_PAYLOAD))
    heated["zones"][0]["state"]["cur_heating"] = 1
    fresh = changed_readings(normalize_tado_zones(heated, zones), cache)
    assert [(r.device_id, r.property, r.value_num) for r in fresh] == [(215, "heating", 1.0)]


# ── device type from name (shared by the MQTT path and the battery poller) ──

def test_device_type_comes_from_the_name_prefix():
    from src.models import device_type_from_name

    assert device_type_from_name("DOOR main") is DeviceType.DOOR
    assert device_type_from_name("WINDOW children") is DeviceType.WINDOW
    assert device_type_from_name("Fibaro Door Sensor") is DeviceType.MISC
    assert device_type_from_name("") is DeviceType.MISC
