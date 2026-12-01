from __future__ import annotations

from .models import fan_speed_name
from .session_tracker import AcEvent


def fact_type(event: AcEvent) -> str:
    if event.event == "start":
        return "ac_started"
    if event.event == "stop":
        return "ac_stopped"
    if event.event == "settings_change":
        return "ac_settings_changed"
    raise ValueError(f"unknown AcEvent.event: {event.event!r}")


def describe(event: AcEvent, device_name: str, room_name: str) -> str:
    if event.event == "settings_change":
        return f"{device_name} ({room_name}): {_changes_text(event)}"

    settings_text = (
        f"{event.mode_name}, setpoint {event.target_temp:.1f}°C, "
        f"fan {event.fan_speed_name}"
    )
    if event.event == "start":
        return f"{device_name} ({room_name}): A/C started — {settings_text}"

    # The duration sits next to "stopped" rather than trailing the settings, so
    # it cannot be read as the length of the stop. The old trailing form
    # (", ran 3 min") was a garden path: Qwen3-4B rendered it as "restarted
    # after a 3-minute stop" — inverting the meaning — where Claude read it
    # correctly. See llm_ab_runs, anomaly_check 2026-07-30 17:19Z.
    duration_text = ""
    if event.duration_seconds is not None:
        duration_text = f" after {_humanise(event.duration_seconds)}"
    return (
        f"{device_name} ({room_name}): A/C stopped{duration_text} — was {settings_text}"
    )


def _changes_text(event: AcEvent) -> str:
    parts: list[str] = []
    if "target_temp" in event.changed and event.target_temp_previous is not None:
        parts.append(
            f"setpoint {event.target_temp_previous:.1f} → {event.target_temp:.1f}°C"
        )
    if "fan_speed" in event.changed and event.fan_speed_previous is not None:
        parts.append(
            f"fan {fan_speed_name(event.fan_speed_previous)} → {event.fan_speed_name}"
        )
    return ", ".join(parts)


def _humanise(seconds: int) -> str:
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min"


def build_metadata(event: AcEvent) -> dict[str, object]:
    return {
        "source": "midea-bridge",
        "midea_device_id": event.device_id,
        "event": event.event,
        "reason": event.reason,
        "mode": event.mode,
        "mode_name": event.mode_name,
        "target_temp": event.target_temp,
        "fan_speed": event.fan_speed,
        "fan_speed_name": event.fan_speed_name,
        "indoor_temp": event.indoor_temp,
        "outdoor_temp": event.outdoor_temp,
        "duration_seconds": event.duration_seconds,
        # Always present, null when not applicable — the fixed-key shape keeps
        # `metadata->'changed' ? 'target_temp'` a reliable query.
        "changed": list(event.changed),
        "target_temp_previous": event.target_temp_previous,
        "fan_speed_previous": event.fan_speed_previous,
        "fan_speed_name_previous": (
            fan_speed_name(event.fan_speed_previous)
            if event.fan_speed_previous is not None
            else None
        ),
    }
