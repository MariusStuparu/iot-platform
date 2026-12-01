import json

import pytest
from pydantic import ValidationError

from src.config import HC3_DEVICE_TYPE, Settings


def test_hc3_device_type_matches_platform_vocabulary():
    """Device 99 (the Tado QuickApp parent) is registered as MISC; the Midea
    QuickApp parent is the same shape."""
    assert HC3_DEVICE_TYPE == "MISC"


def test_device_config_parses_hc3_fields():
    raw = json.dumps([{
        "id": 20890720939954,
        "ip": "192.168.0.217",
        "token": "t",
        "key": "k",
        "hc3_device_id": 109,
        "hc3_room_id": 219,
        "hc3_room_name": "Sufragerie",
    }])
    cfg = Settings(MIDEA_DEVICES=raw).get_device_configs()[0]
    assert cfg.id == 20890720939954
    assert cfg.hc3_device_id == 109
    assert cfg.hc3_device_name == "Midea A/C"
    assert cfg.hc3_room_id == 219
    assert cfg.hc3_room_name == "Sufragerie"


def test_device_config_without_hc3_fields_defaults_to_unmapped():
    """An unmapped device still works — its facts just carry device_id NULL."""
    raw = json.dumps([{"id": 1, "ip": "192.168.0.9"}])
    cfg = Settings(MIDEA_DEVICES=raw).get_device_configs()[0]
    assert cfg.hc3_device_id is None
    assert cfg.hc3_room_id is None


def test_unknown_device_key_is_rejected_at_construction():
    """MIDEA_DEVICES is hand-edited in a k8s secret. A typo used to raise
    TypeError inside DeviceConfig(**entry) — deep in the startup task, where it
    killed the poll loop while /health stayed green. It must fail here, loudly,
    naming the bad key."""
    raw = json.dumps([{"id": 1, "ip": "a", "hc3_room_nmae": "Sufragerie"}])
    with pytest.raises(ValidationError) as excinfo:
        Settings(MIDEA_DEVICES=raw)
    assert "hc3_room_nmae" in str(excinfo.value)


def test_missing_required_device_key_is_rejected():
    raw = json.dumps([{"ip": "192.168.0.9"}])  # no id
    with pytest.raises(ValidationError) as excinfo:
        Settings(MIDEA_DEVICES=raw)
    assert "id" in str(excinfo.value)


def test_non_object_device_entry_is_rejected():
    with pytest.raises(ValidationError):
        Settings(MIDEA_DEVICES=json.dumps(["192.168.0.9"]))


def test_non_array_device_list_is_rejected():
    with pytest.raises(ValidationError):
        Settings(MIDEA_DEVICES=json.dumps({"id": 1, "ip": "a"}))


def test_every_documented_device_key_is_accepted():
    """The full MIDEA_DEVICES shape from the README must survive validation —
    an over-strict validator would be worse than the TypeError it replaced."""
    raw = json.dumps([{
        "id": 1234567890, "ip": "192.168.1.100", "port": 6444,
        "token": "t", "key": "k", "hc3_device_id": 109,
        "hc3_device_name": "Midea A/C", "hc3_room_id": 219,
        "hc3_room_name": "Living Room",
    }])
    assert Settings(MIDEA_DEVICES=raw).get_device_configs()[0].id == 1234567890


def test_postgres_dsn_is_assembled_from_parts():
    settings = Settings(
        MIDEA_DEVICES="[]",
        POSTGRES_HOST="timescaledb",
        POSTGRES_PORT=5432,
        POSTGRES_USER="iot_admin",
        POSTGRES_PASSWORD="secret",
        POSTGRES_DB="iot_sensors",
    )
    assert settings.postgres_dsn == (
        "postgresql://iot_admin:secret@timescaledb:5432/iot_sensors"
    )
