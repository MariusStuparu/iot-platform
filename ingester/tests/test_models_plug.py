from src.models import DeviceType, PlugRole, normalize_z2m_plug


# A real Sonoff S60ZBTPG payload, trimmed of the fields the ingester ignores.
PAYLOAD = {
    "state": "ON",
    "power": 62.5,
    "energy": 12.34,
    "energy_today": 0.4,
    "current": 0.27,
    "voltage": 236.63,
    "linkquality": 228,
    "power_on_behavior": "previous",
    "update": {"installed_version": 4098, "latest_version": 8195},
}

FULL_IDS = {PlugRole.PLUG: 181, PlugRole.AMP: 182, PlugRole.VOLT: 183}


def _by_device(readings):
    out = {}
    for r in readings:
        out.setdefault(r.device_id, {})[r.property] = r
    return out


def test_readings_split_across_plug_amp_and_volt_devices():
    """One Z2M payload feeds the three HC3-side devices the plug already had."""
    readings = normalize_z2m_plug(PAYLOAD, FULL_IDS, "fridge", 220, "Bucatarie")
    by_device = _by_device(readings)

    assert set(by_device) == {181, 182, 183}
    assert set(by_device[181]) == {"power", "energy", "state"}
    assert set(by_device[182]) == {"value"}
    assert set(by_device[183]) == {"value"}


def test_properties_and_units_match_the_hc3_vocabulary():
    """Migrating a plug must not rename its series — power/energy on the plug,
    a bare `value` in A and V on the meter children, exactly as the HC3 bridge
    published them."""
    by_device = _by_device(normalize_z2m_plug(PAYLOAD, FULL_IDS, "fridge", 220, "Bucatarie"))

    assert (by_device[181]["power"].value_num, by_device[181]["power"].unit) == (62.5, "W")
    assert (by_device[181]["energy"].value_num, by_device[181]["energy"].unit) == (12.34, "kWh")
    assert (by_device[182]["value"].value_num, by_device[182]["value"].unit) == (0.27, "A")
    assert (by_device[183]["value"].value_num, by_device[183]["value"].unit) == (236.63, "V")


def test_device_names_and_types_match_the_existing_rows():
    """upsert_device writes device_name on every reading, so a mismatch here
    would silently rename the live devices on the first message."""
    by_device = _by_device(normalize_z2m_plug(PAYLOAD, FULL_IDS, "fridge", 220, "Bucatarie"))

    assert by_device[181]["power"].device_name == "PLUG fridge"
    assert by_device[182]["value"].device_name == "AMP meter fridge"
    assert by_device[183]["value"].device_name == "VOLT meter fridge"
    assert by_device[181]["power"].device_type == DeviceType.PLUG
    assert by_device[182]["value"].device_type == DeviceType.AMP
    assert by_device[183]["value"].device_type == DeviceType.VOLT


def test_relay_state_is_stored_lowercased_as_text():
    by_device = _by_device(normalize_z2m_plug(PAYLOAD, FULL_IDS, "fridge", 220, "Bucatarie"))
    state = by_device[181]["state"]
    assert (state.value_text, state.value_num, state.unit) == ("on", None, None)


def test_room_is_carried_onto_every_device():
    for reading in normalize_z2m_plug(PAYLOAD, FULL_IDS, "fridge", 220, "Bucatarie"):
        assert (reading.room_id, reading.room_name) == (220, "Bucatarie")


def test_plug_without_meter_children_skips_amp_and_volt():
    """The older FGWP102 (device 61, "PLUG dishes") has no meter children — its
    current/voltage must be dropped, not written to an invented device id."""
    readings = normalize_z2m_plug(PAYLOAD, {PlugRole.PLUG: 61}, "dishes", 220, "Bucatarie")
    assert {r.device_id for r in readings} == {61}
    assert {r.property for r in readings} == {"power", "energy", "state"}


def test_absent_fields_are_skipped_not_zeroed():
    """Z2M omits fields it has no fresh value for; a missing power reading must
    not land as 0 W and drag a duty-cycle average down."""
    readings = normalize_z2m_plug({"voltage": 236.6}, FULL_IDS, "fridge", 220, "Bucatarie")
    assert [(r.device_id, r.property) for r in readings] == [(183, "value")]


def test_integer_values_are_stored_as_floats():
    readings = normalize_z2m_plug({"power": 0}, {PlugRole.PLUG: 181}, "fridge", None, None)
    assert readings[0].value_num == 0.0


def test_unmapped_fields_are_ignored():
    """linkquality, update{}, overload_protection{} and friends are noise here —
    a dict value reaching NormalizedReading would stringify into value_text."""
    readings = normalize_z2m_plug(PAYLOAD, FULL_IDS, "fridge", 220, "Bucatarie")
    assert all(r.property in {"power", "energy", "state", "value"} for r in readings)
