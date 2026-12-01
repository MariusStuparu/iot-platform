from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from .models import AcState, fan_speed_name, mode_name


@dataclass(frozen=True, slots=True)
class AcEvent:
    """One start or stop of an A/C session, ready to be written as a fact."""

    device_id: int  # Midea LAN device id, not the HC3 device id
    event: str  # "start" | "stop"
    reason: str  # "power_on" | "power_off" | "mode_change"
    at: datetime
    mode: int
    mode_name: str
    target_temp: float
    fan_speed: int
    fan_speed_name: str
    indoor_temp: float | None
    outdoor_temp: float | None
    duration_seconds: int | None  # stops only; None when the start is unknown
    # Settings changes only. Defaulted so starts and stops construct unchanged.
    changed: tuple[str, ...] = ()  # ("target_temp",), ("fan_speed",), or both
    target_temp_previous: float | None = None
    fan_speed_previous: int | None = None


@dataclass(frozen=True, slots=True)
class _Session:
    mode: int
    started_at: datetime | None  # None => the session began before this process did
    target_temp: float
    fan_speed: int


class SessionTracker:
    """Detects A/C start/stop transitions from a stream of state snapshots.

    A session is a contiguous stretch of power=on at a constant mode. Setpoint
    and fan-speed changes do not split one — they emit a settings_change event
    and the session continues with its original started_at.

    observe() is deliberately synchronous. It performs no I/O, so it cannot be
    interleaved with itself on the event loop and needs no locking, even though
    both the poll loop and the command handler feed it.
    """

    def __init__(self) -> None:
        self._sessions: dict[int, _Session | None] = {}
        self._seen: set[int] = set()

    def observe(self, state: AcState, now: datetime) -> list[AcEvent]:
        return self._offset(self._observe(state, now), now)

    @staticmethod
    def _offset(events: list[AcEvent], now: datetime) -> list[AcEvent]:
        """Give co-emitted events strictly increasing timestamps.

        record() writes them in list order, but consumers order by `time` —
        llm-analyst does ORDER BY f.time DESC — so an identical timestamp on a
        mode change's stop/start pair leaves their order undefined. The shift is
        invisible to duration_seconds, which is whole seconds.
        """
        if len(events) < 2:
            return events
        return [
            replace(event, at=now + timedelta(microseconds=i))
            for i, event in enumerate(events)
        ]

    def _observe(self, state: AcState, now: datetime) -> list[AcEvent]:
        device_id = state.device_id

        if device_id not in self._seen:
            # First observation after start-up: record a baseline without
            # emitting, so a restart never fabricates a start. Same technique as
            # FibaroMQTTBridge.lua's pollDevices ("first poll: record baseline
            # without publishing"). started_at stays None because the real start
            # time is unknowable.
            self._seen.add(device_id)
            self._sessions[device_id] = (
                self._session(state, started_at=None) if state.power else None
            )
            return []

        previous = self._sessions.get(device_id)

        if not state.power:
            if previous is None:
                return []
            self._sessions[device_id] = None
            return [self._stop(state, previous, now, "power_off")]

        if previous is None:
            self._sessions[device_id] = self._session(state, started_at=now)
            return [self._start(state, now, "power_on")]

        if previous.mode != state.mode:
            self._sessions[device_id] = self._session(state, started_at=now)
            return [
                self._stop(state, previous, now, "mode_change"),
                self._start(state, now, "mode_change"),
            ]

        changed: list[str] = []
        if state.target_temp != previous.target_temp:
            changed.append("target_temp")
        if state.fan_speed != previous.fan_speed:
            changed.append("fan_speed")
        if not changed:
            return []

        # started_at is carried over: a settings change does not split a
        # session, so the eventual stop still reports the whole run.
        self._sessions[device_id] = self._session(
            state, started_at=previous.started_at
        )
        return [self._settings_change(state, previous, now, tuple(changed))]

    @staticmethod
    def _session(state: AcState, *, started_at: datetime | None) -> _Session:
        return _Session(
            mode=state.mode,
            started_at=started_at,
            target_temp=state.target_temp,
            fan_speed=state.fan_speed,
        )

    @staticmethod
    def _start(state: AcState, now: datetime, reason: str) -> AcEvent:
        return AcEvent(
            device_id=state.device_id,
            event="start",
            reason=reason,
            at=now,
            mode=state.mode,
            mode_name=mode_name(state.mode),
            target_temp=state.target_temp,
            fan_speed=state.fan_speed,
            fan_speed_name=fan_speed_name(state.fan_speed),
            indoor_temp=state.indoor_temp,
            outdoor_temp=state.outdoor_temp,
            duration_seconds=None,
        )

    @staticmethod
    def _stop(
        state: AcState, previous: _Session, now: datetime, reason: str
    ) -> AcEvent:
        duration: int | None = None
        if previous.started_at is not None:
            duration = int((now - previous.started_at).total_seconds())
        return AcEvent(
            device_id=state.device_id,
            event="stop",
            reason=reason,
            at=now,
            # The mode that just ended — on a mode change, state already carries
            # the new one.
            mode=previous.mode,
            mode_name=mode_name(previous.mode),
            target_temp=state.target_temp,
            fan_speed=state.fan_speed,
            fan_speed_name=fan_speed_name(state.fan_speed),
            indoor_temp=state.indoor_temp,
            outdoor_temp=state.outdoor_temp,
            duration_seconds=duration,
        )

    @staticmethod
    def _settings_change(
        state: AcState,
        previous: _Session,
        now: datetime,
        changed: tuple[str, ...],
    ) -> AcEvent:
        return AcEvent(
            device_id=state.device_id,
            event="settings_change",
            reason="settings_change",
            at=now,
            mode=state.mode,
            mode_name=mode_name(state.mode),
            target_temp=state.target_temp,
            fan_speed=state.fan_speed,
            fan_speed_name=fan_speed_name(state.fan_speed),
            indoor_temp=state.indoor_temp,
            outdoor_temp=state.outdoor_temp,
            duration_seconds=None,
            changed=changed,
            target_temp_previous=(
                previous.target_temp if "target_temp" in changed else None
            ),
            fan_speed_previous=(
                previous.fan_speed if "fan_speed" in changed else None
            ),
        )
