from src.models import PlugRole, normalize_z2m_plug
from src.mqtt_client import changed_readings


IDS = {PlugRole.PLUG: 210, PlugRole.AMP: 211, PlugRole.VOLT: 212}


def _readings(payload):
    return normalize_z2m_plug(payload, IDS, "tv", 219, "Sufragerie")


def test_first_message_writes_everything():
    """Unlike the Lua bridge, the first value seen is written rather than kept
    as a silent baseline — otherwise a restarted pod has no record of the
    current state until something happens to change."""
    cache = {}
    fresh = changed_readings(_readings({"power": 0, "voltage": 236.6, "state": "ON"}), cache)
    assert {(r.device_id, r.property) for r in fresh} == {
        (210, "power"), (210, "state"), (212, "value")
    }


def test_identical_repeat_writes_nothing():
    cache = {}
    payload = {"power": 0, "voltage": 236.6, "state": "ON"}
    changed_readings(_readings(payload), cache)
    assert changed_readings(_readings(payload), cache) == []


def test_only_the_changed_property_is_written():
    cache = {}
    changed_readings(_readings({"power": 0, "voltage": 236.6, "state": "ON"}), cache)
    fresh = changed_readings(_readings({"power": 62.5, "voltage": 236.6, "state": "ON"}), cache)
    assert [(r.device_id, r.property, r.value_num) for r in fresh] == [(210, "power", 62.5)]


def test_value_returning_to_a_previous_value_is_written():
    """The cache holds the last value, not every value ever seen — a plug going
    0 → 62.5 → 0 must write all three, or a duty cycle collapses."""
    cache = {}
    changed_readings(_readings({"power": 0}), cache)
    assert len(changed_readings(_readings({"power": 62.5}), cache)) == 1
    assert len(changed_readings(_readings({"power": 0}), cache)) == 1


def test_text_and_numeric_properties_are_tracked_independently():
    cache = {}
    changed_readings(_readings({"power": 0, "state": "ON"}), cache)
    fresh = changed_readings(_readings({"power": 0, "state": "OFF"}), cache)
    assert [(r.property, r.value_text) for r in fresh] == [("state", "off")]


def test_same_property_on_different_devices_does_not_collide():
    """AMP and VOLT children both use the property name `value`, so a cache
    keyed on property alone would let a voltage reading mask a current one."""
    cache = {}
    changed_readings(_readings({"current": 0.0, "voltage": 0.0}), cache)
    fresh = changed_readings(_readings({"current": 0.27, "voltage": 0.0}), cache)
    assert [(r.device_id, r.value_num) for r in fresh] == [(211, 0.27)]


def test_absent_field_does_not_evict_the_cached_value():
    """Z2M omits fields it has no fresh reading for. A payload without `power`
    must not make the next identical `power` look like a change."""
    cache = {}
    changed_readings(_readings({"power": 0, "voltage": 236.6}), cache)
    changed_readings(_readings({"voltage": 236.6}), cache)
    assert changed_readings(_readings({"power": 0, "voltage": 236.6}), cache) == []


def test_cache_is_isolated_per_caller():
    cache_a, cache_b = {}, {}
    changed_readings(_readings({"power": 0}), cache_a)
    assert len(changed_readings(_readings({"power": 0}), cache_b)) == 1
