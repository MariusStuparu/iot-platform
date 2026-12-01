from datetime import datetime, timedelta, timezone

from src.models import AcState, fan_speed_name, mode_name
from src.session_tracker import SessionTracker

T0 = datetime(2026, 7, 30, 12, 0, 0, tzinfo=timezone.utc)


def _state(power: bool, mode: int = 2, target_temp: float = 24.0,
           fan_speed: int = 102) -> AcState:
    return AcState(
        device_id=1,
        power=power,
        mode=mode,
        target_temp=target_temp,
        indoor_temp=26.3,
        outdoor_temp=31.0,
        fan_speed=fan_speed,
        swing_mode=0,
    )


def test_mode_name_maps_known_and_unknown():
    assert mode_name(2) == "cool"
    assert mode_name(4) == "heat"
    assert mode_name(99) == "unknown"


def test_fan_speed_name_maps_auto_known_and_unknown():
    assert fan_speed_name(102) == "auto"
    assert fan_speed_name(40) == "low"
    assert fan_speed_name(37) == "37"


def test_first_observation_establishes_baseline_without_emitting():
    """A restart must never fabricate a start — the bridge has no memory of the
    session that was already running."""
    tracker = SessionTracker()
    assert tracker.observe(_state(power=True), T0) == []


def test_power_on_emits_single_start():
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    events = tracker.observe(_state(power=True, mode=2), T0 + timedelta(minutes=1))
    assert len(events) == 1
    assert events[0].event == "start"
    assert events[0].reason == "power_on"
    assert events[0].mode_name == "cool"
    assert events[0].duration_seconds is None


def test_power_off_emits_stop_with_duration():
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(_state(power=True), T0 + timedelta(minutes=1))
    events = tracker.observe(_state(power=False), T0 + timedelta(minutes=48))
    assert len(events) == 1
    assert events[0].event == "stop"
    assert events[0].reason == "power_off"
    assert events[0].duration_seconds == 47 * 60


def test_mode_change_emits_stop_then_start():
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(_state(power=True, mode=2), T0 + timedelta(minutes=1))
    events = tracker.observe(_state(power=True, mode=4), T0 + timedelta(minutes=31))
    assert [e.event for e in events] == ["stop", "start"]
    # The stop reports the mode that just ended, not the new one.
    assert events[0].mode_name == "cool"
    assert events[0].reason == "mode_change"
    assert events[0].duration_seconds == 30 * 60
    assert events[1].mode_name == "heat"
    assert events[1].reason == "mode_change"


def test_steady_state_emits_nothing():
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(_state(power=True), T0 + timedelta(minutes=1))
    assert tracker.observe(_state(power=True), T0 + timedelta(minutes=2)) == []


def test_mode_change_while_powered_off_emits_nothing():
    """Mode is only meaningful while running; a unit sitting off must not
    produce a stop/start pair."""
    tracker = SessionTracker()
    tracker.observe(_state(power=False, mode=2), T0)
    assert tracker.observe(_state(power=False, mode=4), T0 + timedelta(minutes=1)) == []


def test_first_stop_after_restart_has_no_duration():
    """The tracker never saw the start, so it cannot invent an elapsed time."""
    tracker = SessionTracker()
    tracker.observe(_state(power=True), T0)  # baseline: already running
    events = tracker.observe(_state(power=False), T0 + timedelta(minutes=10))
    assert len(events) == 1
    assert events[0].event == "stop"
    assert events[0].duration_seconds is None


def test_setpoint_change_emits_one_settings_fact():
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(_state(power=True, target_temp=23.0), T0 + timedelta(minutes=1))
    events = tracker.observe(
        _state(power=True, target_temp=21.0), T0 + timedelta(minutes=2)
    )
    assert len(events) == 1
    assert events[0].event == "settings_change"
    assert events[0].reason == "settings_change"
    assert events[0].changed == ("target_temp",)
    assert events[0].target_temp_previous == 23.0
    assert events[0].target_temp == 21.0
    assert events[0].fan_speed_previous is None
    assert events[0].duration_seconds is None


def test_fan_change_emits_one_settings_fact():
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(_state(power=True, fan_speed=102), T0 + timedelta(minutes=1))
    events = tracker.observe(
        _state(power=True, fan_speed=40), T0 + timedelta(minutes=2)
    )
    assert len(events) == 1
    assert events[0].changed == ("fan_speed",)
    assert events[0].fan_speed_previous == 102
    assert events[0].fan_speed == 40
    assert events[0].target_temp_previous is None


def test_simultaneous_setpoint_and_fan_change_emits_one_fact():
    """One fact carrying both, not two facts — chosen to keep the facts table
    and the LLM analyst's prompt window quiet."""
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(
        _state(power=True, target_temp=23.0, fan_speed=102), T0 + timedelta(minutes=1)
    )
    events = tracker.observe(
        _state(power=True, target_temp=21.0, fan_speed=40), T0 + timedelta(minutes=2)
    )
    assert len(events) == 1
    assert events[0].changed == ("target_temp", "fan_speed")
    assert events[0].target_temp_previous == 23.0
    assert events[0].fan_speed_previous == 102


def test_unchanged_settings_emit_nothing():
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(_state(power=True), T0 + timedelta(minutes=1))
    assert tracker.observe(_state(power=True), T0 + timedelta(minutes=2)) == []


def test_settings_change_while_powered_off_emits_nothing():
    """Setpoint and fan follow the same rule as mode: only meaningful while
    running. Dialling in a temperature before switching on is not an event."""
    tracker = SessionTracker()
    tracker.observe(_state(power=False, target_temp=23.0), T0)
    events = tracker.observe(
        _state(power=False, target_temp=21.0, fan_speed=40), T0 + timedelta(minutes=1)
    )
    assert events == []


def test_settings_change_coinciding_with_mode_change_emits_no_settings_fact():
    """The stop/start pair already carries the new setpoint and fan, so a third
    fact would be redundant."""
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(
        _state(power=True, mode=2, target_temp=23.0, fan_speed=102),
        T0 + timedelta(minutes=1),
    )
    events = tracker.observe(
        _state(power=True, mode=4, target_temp=21.0, fan_speed=40),
        T0 + timedelta(minutes=2),
    )
    assert [e.event for e in events] == ["stop", "start"]
    assert all(e.changed == () for e in events)

    # The rebaselined session must carry the *new* state's setpoint/fan, not
    # the old mode's — otherwise observing the same (unchanged) state again
    # would be compared against stale values and emit a phantom
    # settings_change one poll later.
    assert tracker.observe(
        _state(power=True, mode=4, target_temp=21.0, fan_speed=40),
        T0 + timedelta(minutes=3),
    ) == []


def test_settings_change_preserves_session_start():
    """A settings change must not split the session — the later stop still
    reports the whole run."""
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(_state(power=True, target_temp=23.0), T0 + timedelta(minutes=1))
    tracker.observe(_state(power=True, target_temp=21.0), T0 + timedelta(minutes=10))
    events = tracker.observe(_state(power=False), T0 + timedelta(minutes=31))
    assert len(events) == 1
    assert events[0].event == "stop"
    assert events[0].duration_seconds == 30 * 60


def test_baseline_captures_settings_so_first_change_is_detected():
    """The restart baseline must record setpoint and fan too, or the first
    change after a restart would be missed."""
    tracker = SessionTracker()
    tracker.observe(_state(power=True, target_temp=23.0), T0)  # baseline, running
    events = tracker.observe(
        _state(power=True, target_temp=21.0), T0 + timedelta(minutes=1)
    )
    assert len(events) == 1
    assert events[0].changed == ("target_temp",)
    assert events[0].target_temp_previous == 23.0


def test_co_emitted_events_get_strictly_increasing_timestamps():
    """llm-analyst orders facts with ORDER BY f.time DESC, so an identical
    timestamp on a mode-change pair makes their order nondeterministic."""
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(_state(power=True, mode=2), T0 + timedelta(minutes=1))
    at = T0 + timedelta(minutes=2)
    events = tracker.observe(_state(power=True, mode=4), at)
    assert [e.event for e in events] == ["stop", "start"]
    assert events[0].at == at
    assert events[1].at == at + timedelta(microseconds=1)
    assert events[0].at < events[1].at


def test_single_event_keeps_the_exact_observation_time():
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    at = T0 + timedelta(minutes=1)
    events = tracker.observe(_state(power=True), at)
    assert len(events) == 1
    assert events[0].at == at
