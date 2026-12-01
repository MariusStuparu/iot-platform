from datetime import datetime, timezone

import pytest

from src.facts import _humanise, build_metadata, describe, fact_type
from src.models import fan_speed_name
from src.session_tracker import AcEvent

T0 = datetime(2026, 7, 30, 12, 0, 0, tzinfo=timezone.utc)


def _event(event: str = "start", reason: str = "power_on",
           duration_seconds: int | None = None) -> AcEvent:
    return AcEvent(
        device_id=20890720939954,
        event=event,
        reason=reason,
        at=T0,
        mode=2,
        mode_name="cool",
        target_temp=24.0,
        fan_speed=102,
        fan_speed_name="auto",
        indoor_temp=26.3,
        outdoor_temp=31.0,
        duration_seconds=duration_seconds,
    )


def test_fact_type_maps_start_and_stop():
    assert fact_type(_event(event="start")) == "ac_started"
    assert fact_type(_event(event="stop")) == "ac_stopped"


def test_describe_start():
    text = describe(_event(), "Midea A/C", "Sufragerie")
    assert text == "Midea A/C (Sufragerie): A/C started — cool, setpoint 24.0°C, fan auto"


def test_describe_stop_includes_duration():
    text = describe(
        _event(event="stop", reason="power_off", duration_seconds=47 * 60),
        "Midea A/C", "Sufragerie",
    )
    assert text == (
        "Midea A/C (Sufragerie): A/C stopped after 47 min — was cool, "
        "setpoint 24.0°C, fan auto"
    )


def test_describe_stop_duration_cannot_be_read_as_the_length_of_the_stop():
    """The duration must sit next to "stopped", not trail the settings.

    The old trailing form (", ran 47 min") was a garden path — Qwen3-4B read it
    as "restarted after a 47-minute stop", inverting the meaning, while Claude
    read it correctly (llm_ab_runs, anomaly_check 2026-07-30 17:19Z).
    """
    text = describe(
        _event(event="stop", reason="power_off", duration_seconds=47 * 60),
        "Midea A/C", "Sufragerie",
    )
    assert "A/C stopped after 47 min" in text
    assert not text.rstrip().endswith("47 min")


def test_describe_stop_omits_unknown_duration():
    text = describe(_event(event="stop", reason="power_off"), "Midea A/C", "Sufragerie")
    assert text == "Midea A/C (Sufragerie): A/C stopped — was cool, setpoint 24.0°C, fan auto"
    assert "after" not in text


def test_describe_stop_formats_multi_hour_duration():
    text = describe(
        _event(event="stop", reason="power_off", duration_seconds=3 * 3600 + 25 * 60),
        "Midea A/C", "Sufragerie",
    )
    assert text == (
        "Midea A/C (Sufragerie): A/C stopped after 3 h 25 min — was cool, "
        "setpoint 24.0°C, fan auto"
    )


def test_humanise_boundaries():
    assert _humanise(0) == "0 min"
    assert _humanise(59) == "0 min"
    assert _humanise(60) == "1 min"
    assert _humanise(3599) == "59 min"
    assert _humanise(3600) == "1 h 0 min"
    assert _humanise(7200) == "2 h 0 min"


def test_build_metadata_carries_every_field():
    meta = build_metadata(_event(event="stop", reason="mode_change", duration_seconds=1800))
    assert meta == {
        "source": "midea-bridge",
        "midea_device_id": 20890720939954,
        "event": "stop",
        "reason": "mode_change",
        "mode": 2,
        "mode_name": "cool",
        "target_temp": 24.0,
        "fan_speed": 102,
        "fan_speed_name": "auto",
        "indoor_temp": 26.3,
        "outdoor_temp": 31.0,
        "duration_seconds": 1800,
        "changed": [],
        "target_temp_previous": None,
        "fan_speed_previous": None,
        "fan_speed_name_previous": None,
    }


def _settings_event(
    changed: tuple[str, ...] = ("target_temp",),
    target_temp: float = 21.0,
    target_temp_previous: float | None = 23.0,
    fan_speed: int = 102,
    fan_speed_previous: int | None = None,
) -> AcEvent:
    return AcEvent(
        device_id=20890720939954,
        event="settings_change",
        reason="settings_change",
        at=T0,
        mode=2,
        mode_name="cool",
        target_temp=target_temp,
        fan_speed=fan_speed,
        fan_speed_name=fan_speed_name(fan_speed),
        indoor_temp=26.3,
        outdoor_temp=31.0,
        duration_seconds=None,
        changed=changed,
        target_temp_previous=target_temp_previous,
        fan_speed_previous=fan_speed_previous,
    )


def test_fact_type_maps_settings_change():
    assert fact_type(_settings_event()) == "ac_settings_changed"


def test_fact_type_raises_on_unknown_event():
    """swing/eco/turbo (or any other future AcEvent.event) must not silently
    fall through to a mislabelled fact — fail loudly instead."""
    with pytest.raises(ValueError, match="swing_change"):
        fact_type(_event(event="swing_change"))


def test_describe_setpoint_change_only():
    text = describe(_settings_event(), "Midea A/C", "Sufragerie")
    assert text == "Midea A/C (Sufragerie): setpoint 23.0 → 21.0°C"


def test_describe_fan_change_only():
    text = describe(
        _settings_event(
            changed=("fan_speed",),
            target_temp_previous=None,
            fan_speed=40,
            fan_speed_previous=102,
        ),
        "Midea A/C",
        "Sufragerie",
    )
    assert text == "Midea A/C (Sufragerie): fan auto → low"


def test_describe_both_changes():
    text = describe(
        _settings_event(
            changed=("target_temp", "fan_speed"),
            fan_speed=40,
            fan_speed_previous=102,
        ),
        "Midea A/C",
        "Sufragerie",
    )
    assert text == "Midea A/C (Sufragerie): setpoint 23.0 → 21.0°C, fan auto → low"


def test_build_metadata_for_settings_change():
    meta = build_metadata(
        _settings_event(
            changed=("target_temp", "fan_speed"),
            fan_speed=40,
            fan_speed_previous=102,
        )
    )
    assert meta["changed"] == ["target_temp", "fan_speed"]
    assert meta["target_temp_previous"] == 23.0
    assert meta["fan_speed_previous"] == 102
    assert meta["fan_speed_name_previous"] == "auto"
    assert meta["fan_speed_name"] == "low"
    assert meta["duration_seconds"] is None
    assert len(meta) == 16


def test_build_metadata_for_start_has_inert_change_fields():
    """Existing ac_started/ac_stopped facts are live in production — the new
    keys must be present and empty, never absent."""
    meta = build_metadata(_event())
    assert meta["changed"] == []
    assert meta["target_temp_previous"] is None
    assert meta["fan_speed_previous"] is None
    assert meta["fan_speed_name_previous"] is None
    assert len(meta) == 16
