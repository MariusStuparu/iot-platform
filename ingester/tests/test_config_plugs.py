import json

import pytest
from pydantic import ValidationError

from src.config import PlugRole, Settings


FRIDGE = {
    "friendly_name": "plug_fridge",
    "name": "fridge",
    "plug_device_id": 181,
    "amp_device_id": 182,
    "volt_device_id": 183,
    "room_id": 220,
    "room_name": "Bucatarie",
}


def test_default_is_no_plugs():
    assert Settings().get_plug_configs() == []


def test_plug_parses_into_role_keyed_device_ids():
    plug = Settings(Z2M_PLUGS=json.dumps([FRIDGE])).get_plug_configs()[0]
    assert plug.friendly_name == "plug_fridge"
    assert plug.name == "fridge"
    assert plug.device_ids == {PlugRole.PLUG: 181, PlugRole.AMP: 182, PlugRole.VOLT: 183}
    assert (plug.room_id, plug.room_name) == (220, "Bucatarie")


def test_meter_children_are_optional():
    raw = json.dumps([{"friendly_name": "plug_dishes", "name": "dishes", "plug_device_id": 61}])
    plug = Settings(Z2M_PLUGS=raw).get_plug_configs()[0]
    assert plug.device_ids == {PlugRole.PLUG: 61}
    assert (plug.room_id, plug.room_name) == (None, None)


def test_multiple_plugs_are_parsed_in_order():
    washing = dict(FRIDGE, friendly_name="plug_washing", name="washing",
                   plug_device_id=193, amp_device_id=194, volt_device_id=195)
    plugs = Settings(Z2M_PLUGS=json.dumps([FRIDGE, washing])).get_plug_configs()
    assert [p.name for p in plugs] == ["fridge", "washing"]


def test_unknown_key_is_rejected_at_construction():
    """Z2M_PLUGS is hand-edited in a k8s Secret. PlugConfig is keyword-only, so
    a typo would otherwise raise TypeError at import of mqtt_client."""
    raw = json.dumps([dict(FRIDGE, room_nmae="Bucatarie")])
    with pytest.raises(ValidationError) as excinfo:
        Settings(Z2M_PLUGS=raw)
    assert "room_nmae" in str(excinfo.value)


def test_missing_required_key_is_rejected():
    raw = json.dumps([{"friendly_name": "plug_fridge", "name": "fridge"}])  # no plug_device_id
    with pytest.raises(ValidationError) as excinfo:
        Settings(Z2M_PLUGS=raw)
    assert "plug_device_id" in str(excinfo.value)


def test_duplicate_friendly_name_is_rejected():
    raw = json.dumps([FRIDGE, dict(FRIDGE, plug_device_id=193, amp_device_id=194,
                                   volt_device_id=195)])
    with pytest.raises(ValidationError) as excinfo:
        Settings(Z2M_PLUGS=raw)
    assert "plug_fridge" in str(excinfo.value)


def test_duplicate_device_id_is_rejected():
    """Two plugs sharing an id would interleave two appliances into one series —
    unrecoverable once written, so it has to fail before the pod starts."""
    washing = dict(FRIDGE, friendly_name="plug_washing", name="washing",
                   plug_device_id=193, amp_device_id=182, volt_device_id=195)
    with pytest.raises(ValidationError) as excinfo:
        Settings(Z2M_PLUGS=json.dumps([FRIDGE, washing]))
    assert "182" in str(excinfo.value)


def test_device_id_collision_within_one_plug_is_rejected():
    raw = json.dumps([dict(FRIDGE, amp_device_id=181)])
    with pytest.raises(ValidationError):
        Settings(Z2M_PLUGS=raw)


def test_malformed_json_is_rejected():
    with pytest.raises(ValidationError):
        Settings(Z2M_PLUGS="[{oops}]")


def test_non_array_is_rejected():
    with pytest.raises(ValidationError) as excinfo:
        Settings(Z2M_PLUGS=json.dumps(FRIDGE))
    assert "JSON array" in str(excinfo.value)


def test_non_object_entry_is_rejected():
    with pytest.raises(ValidationError):
        Settings(Z2M_PLUGS=json.dumps(["plug_fridge"]))
