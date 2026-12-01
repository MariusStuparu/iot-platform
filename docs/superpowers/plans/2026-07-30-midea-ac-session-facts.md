# Midea A/C Session Facts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Write an `ac_started` / `ac_stopped` fact to TimescaleDB every time the Midea air conditioner starts, stops, or changes mode, capturing operating mode, target temperature, and fan speed.

**Architecture:** The `midea-bridge` service gains a background poll loop that reads A/C state on the existing `MIDEA_POLL_INTERVAL`, detects transitions against in-memory session state, and writes facts directly via asyncpg — the same pattern `llm-analyst` and `ml-analyst` already use. Transition detection lives in a pure synchronous module with no I/O so it is trivially testable and cannot interleave with itself on the event loop.

**Tech Stack:** Python 3.14, asyncio, asyncpg, pydantic-settings, structlog, FastAPI, msmart-ng, pytest, uv workspace, k3s.

**Spec:** `docs/superpowers/specs/2026-07-30-midea-ac-session-facts-design.md`

## Global Constraints

- **Never run git commands.** The user handles all git operations on this machine (global CLAUDE.md). Commit steps below state exactly what to stage and the message to use — present them to the user, do not execute them.
- Python 3.14, async throughout, no blocking I/O.
- Type hints on all function signatures. `just typecheck` must stay at **0 errors** repo-wide — a red result is your change, not inherited debt.
- Relative imports within packages: `from .config import settings`.
- `structlog` for logging, with contextual fields rather than f-strings.
- `pydantic-settings` for config, module-level `settings = Settings()` singleton.
- Parameterized SQL only — no string interpolation.
- Private helpers prefixed with `_`.
- Bool before int in `isinstance` checks (bool subclasses int).
- Tests are excluded from pyright (`[tool.pyright] exclude` in root `pyproject.toml`) because they inject duck-typed fakes. Follow the `_FakeConn` pattern in `llm-analyst/tests/test_db_ab.py`.
- Run tests with `uv run pytest midea-bridge/tests -q` from the repo root.
- Every pod directory must keep an explanatory `README.md` up to date.

---

## File Structure

| File | Responsibility |
|---|---|
| `midea-bridge/src/models.py` (modify) | Add module-level `mode_name()` / `fan_speed_name()` helpers; `AcState` properties delegate to them |
| `midea-bridge/src/session_tracker.py` (create) | Pure sync transition detection. `AcEvent`, `SessionTracker.observe()` |
| `midea-bridge/src/facts.py` (create) | Pure formatting: `fact_type()`, `describe()`, `build_metadata()` |
| `midea-bridge/src/config.py` (modify) | `POSTGRES_*` settings, `postgres_dsn`, `hc3_*` fields on `DeviceConfig`, `HC3_DEVICE_TYPE` |
| `midea-bridge/src/db.py` (create) | asyncpg pool, `ensure_device()`, `insert_fact()` |
| `midea-bridge/src/poller.py` (create) | `register_devices()`, `record()`, `poll_loop()` — the only module doing both I/O and orchestration |
| `midea-bridge/src/main.py` (modify) | Start poll task in lifespan; feed `send_command` results to the tracker |
| `midea-bridge/pyproject.toml` (modify) | Add `asyncpg`, add pytest config block |
| `midea-bridge/tests/` (create) | `conftest.py`, `test_session_tracker.py`, `test_facts.py`, `test_config.py`, `test_db.py`, `test_poller.py` |
| `k8s/midea-bridge.yaml` (modify) | `POSTGRES_*` env from `iot-secrets` |
| `midea-bridge/README.md` (modify) | Document the fact path and new env vars |

---

### Task 1: Name helpers and session tracker

The heart of the feature: pure, synchronous transition detection with no I/O.

**Files:**
- Modify: `midea-bridge/src/models.py:19-29`
- Create: `midea-bridge/src/session_tracker.py`
- Create: `midea-bridge/tests/conftest.py`
- Test: `midea-bridge/tests/test_session_tracker.py`

**Interfaces:**
- Consumes: `AcState` from `midea-bridge/src/models.py` (existing).
- Produces:
  - `models.mode_name(mode: int) -> str`
  - `models.fan_speed_name(fan_speed: int) -> str`
  - `session_tracker.AcEvent` — frozen dataclass with fields `device_id: int`, `event: str`, `reason: str`, `at: datetime`, `mode: int`, `mode_name: str`, `target_temp: float`, `fan_speed: int`, `fan_speed_name: str`, `indoor_temp: float | None`, `outdoor_temp: float | None`, `duration_seconds: int | None`
  - `session_tracker.SessionTracker.observe(state: AcState, now: datetime) -> list[AcEvent]`

- [ ] **Step 1: Create the test package scaffolding**

Create `midea-bridge/tests/conftest.py` — identical in purpose to `llm-analyst/tests/conftest.py`, making `import src.<module>` resolve:

```python
import os
import sys

# Make `import src.<module>` work — src is the package run as `python -m src.main`.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
```

Add the pytest config block to `midea-bridge/pyproject.toml`, after the `[tool.setuptools.packages.find]` section:

```toml
[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
```

- [ ] **Step 2: Write the failing tests**

Create `midea-bridge/tests/test_session_tracker.py`:

```python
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


def test_setpoint_and_fan_changes_do_not_split_a_session():
    tracker = SessionTracker()
    tracker.observe(_state(power=False), T0)
    tracker.observe(_state(power=True, target_temp=24.0, fan_speed=102), T0 + timedelta(minutes=1))
    events = tracker.observe(
        _state(power=True, target_temp=21.0, fan_speed=40), T0 + timedelta(minutes=2)
    )
    assert events == []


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
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest midea-bridge/tests/test_session_tracker.py -q`
Expected: FAIL — `ImportError: cannot import name 'mode_name' from 'src.models'`

- [ ] **Step 4: Add the name helpers to `models.py`**

Insert above `class AcState` in `midea-bridge/src/models.py`:

```python
MODE_NAMES: dict[int, str] = {1: "auto", 2: "cool", 3: "dry", 4: "heat", 5: "fan"}
FAN_SPEED_NAMES: dict[int, str] = {20: "silent", 40: "low", 60: "medium", 80: "high", 100: "full"}


def mode_name(mode: int) -> str:
    return MODE_NAMES.get(mode, "unknown")


def fan_speed_name(fan_speed: int) -> str:
    if fan_speed == 102:
        return "auto"
    return FAN_SPEED_NAMES.get(fan_speed, str(fan_speed))
```

Replace the two `AcState` property bodies (currently lines 19-29) so they delegate — the mapping now has a single definition usable without an `AcState` instance:

```python
    @property
    def mode_name(self) -> str:
        return mode_name(self.mode)

    @property
    def fan_speed_name(self) -> str:
        return fan_speed_name(self.fan_speed)
```

- [ ] **Step 5: Write `session_tracker.py`**

Create `midea-bridge/src/session_tracker.py`:

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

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


@dataclass(frozen=True, slots=True)
class _Session:
    mode: int
    started_at: datetime | None  # None => the session began before this process did


class SessionTracker:
    """Detects A/C start/stop transitions from a stream of state snapshots.

    A session is a contiguous stretch of power=on at a constant mode. Setpoint
    and fan-speed changes do not split one.

    observe() is deliberately synchronous. It performs no I/O, so it cannot be
    interleaved with itself on the event loop and needs no locking, even though
    both the poll loop and the command handler feed it.
    """

    def __init__(self) -> None:
        self._sessions: dict[int, _Session | None] = {}
        self._seen: set[int] = set()

    def observe(self, state: AcState, now: datetime) -> list[AcEvent]:
        device_id = state.device_id

        if device_id not in self._seen:
            # First observation after start-up: record a baseline without
            # emitting, so a restart never fabricates a start. Same technique as
            # FibaroMQTTBridge.lua's pollDevices ("first poll: record baseline
            # without publishing"). started_at stays None because the real start
            # time is unknowable.
            self._seen.add(device_id)
            self._sessions[device_id] = (
                _Session(mode=state.mode, started_at=None) if state.power else None
            )
            return []

        previous = self._sessions.get(device_id)

        if not state.power:
            if previous is None:
                return []
            self._sessions[device_id] = None
            return [self._stop(state, previous, now, "power_off")]

        if previous is None:
            self._sessions[device_id] = _Session(mode=state.mode, started_at=now)
            return [self._start(state, now, "power_on")]

        if previous.mode == state.mode:
            return []

        self._sessions[device_id] = _Session(mode=state.mode, started_at=now)
        return [
            self._stop(state, previous, now, "mode_change"),
            self._start(state, now, "mode_change"),
        ]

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
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest midea-bridge/tests/test_session_tracker.py -q`
Expected: PASS — 10 passed

- [ ] **Step 7: Typecheck**

Run: `just typecheck midea-bridge`
Expected: `0 errors, 0 warnings, 0 informations`

- [ ] **Step 8: Commit** *(present to the user — do not run)*

```bash
git add midea-bridge/src/models.py midea-bridge/src/session_tracker.py \
        midea-bridge/tests/conftest.py midea-bridge/tests/test_session_tracker.py \
        midea-bridge/pyproject.toml
git commit -m "feat(midea-bridge): detect A/C start/stop session transitions"
```

---

### Task 2: Fact formatting

Pure functions turning an `AcEvent` into the three columns a fact row needs.

**Files:**
- Create: `midea-bridge/src/facts.py`
- Test: `midea-bridge/tests/test_facts.py`

**Interfaces:**
- Consumes: `session_tracker.AcEvent` (Task 1).
- Produces:
  - `facts.fact_type(event: AcEvent) -> str`
  - `facts.describe(event: AcEvent, device_name: str, room_name: str) -> str`
  - `facts.build_metadata(event: AcEvent) -> dict[str, object]`

- [ ] **Step 1: Write the failing tests**

Create `midea-bridge/tests/test_facts.py`:

```python
from datetime import datetime, timezone

from src.facts import build_metadata, describe, fact_type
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
        "Midea A/C (Sufragerie): A/C stopped — was cool, setpoint 24.0°C, "
        "fan auto, ran 47 min"
    )


def test_describe_stop_omits_unknown_duration():
    text = describe(_event(event="stop", reason="power_off"), "Midea A/C", "Sufragerie")
    assert text == "Midea A/C (Sufragerie): A/C stopped — was cool, setpoint 24.0°C, fan auto"
    assert "ran" not in text


def test_describe_stop_formats_multi_hour_duration():
    text = describe(
        _event(event="stop", reason="power_off", duration_seconds=3 * 3600 + 25 * 60),
        "Midea A/C", "Sufragerie",
    )
    assert text.endswith("ran 3 h 25 min")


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
    }
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest midea-bridge/tests/test_facts.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'src.facts'`

- [ ] **Step 3: Write `facts.py`**

Create `midea-bridge/src/facts.py`:

```python
from __future__ import annotations

from .session_tracker import AcEvent


def fact_type(event: AcEvent) -> str:
    return "ac_started" if event.event == "start" else "ac_stopped"


def describe(event: AcEvent, device_name: str, room_name: str) -> str:
    settings_text = (
        f"{event.mode_name}, setpoint {event.target_temp:.1f}°C, "
        f"fan {event.fan_speed_name}"
    )
    if event.event == "start":
        return f"{device_name} ({room_name}): A/C started — {settings_text}"

    text = f"{device_name} ({room_name}): A/C stopped — was {settings_text}"
    if event.duration_seconds is not None:
        text += f", ran {_humanise(event.duration_seconds)}"
    return text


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
    }
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest midea-bridge/tests/test_facts.py -q`
Expected: PASS — 6 passed

- [ ] **Step 5: Typecheck**

Run: `just typecheck midea-bridge`
Expected: `0 errors`

- [ ] **Step 6: Commit** *(present to the user — do not run)*

```bash
git add midea-bridge/src/facts.py midea-bridge/tests/test_facts.py
git commit -m "feat(midea-bridge): format A/C session events as fact rows"
```

---

### Task 3: Config — Postgres settings and HC3 device mapping

**Files:**
- Modify: `midea-bridge/src/config.py`
- Test: `midea-bridge/tests/test_config.py`

**Interfaces:**
- Produces:
  - `config.HC3_DEVICE_TYPE: str` — the constant `"MISC"`
  - `DeviceConfig` gains keyword args `hc3_device_id: int | None = None`, `hc3_device_name: str = "Midea A/C"`, `hc3_room_id: int | None = None`, `hc3_room_name: str | None = None`
  - `Settings.postgres_dsn -> str` plus `postgres_host/port/user/password/db`

- [ ] **Step 1: Write the failing tests**

Create `midea-bridge/tests/test_config.py`:

```python
import json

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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest midea-bridge/tests/test_config.py -q`
Expected: FAIL — `ImportError: cannot import name 'HC3_DEVICE_TYPE' from 'src.config'`

- [ ] **Step 3: Update `config.py`**

Add the constant above `class DeviceConfig` in `midea-bridge/src/config.py`:

```python
# devices.device_type vocabulary is a short uppercase code. QuickApp parents are
# MISC — see device 99 "Tado® Thermostat", the same shape in the same room.
HC3_DEVICE_TYPE = "MISC"
```

Replace the `DeviceConfig.__init__` signature and body:

```python
class DeviceConfig:
    """Single Midea device configuration parsed from MIDEA_DEVICES JSON."""

    def __init__(self, *, id: int, ip: str, port: int = 6444, token: str = "",
                 key: str = "", hc3_device_id: int | None = None,
                 hc3_device_name: str = "Midea A/C", hc3_room_id: int | None = None,
                 hc3_room_name: str | None = None) -> None:
        self.id = id
        self.ip = ip
        self.port = port
        self.token = token
        self.key = key
        # The Midea LAN id overflows Postgres integer and is absent from the
        # devices table, so facts anchor to the HC3 QuickApp parent instead.
        # Without a mapping, facts are still written with device_id NULL.
        self.hc3_device_id = hc3_device_id
        self.hc3_device_name = hc3_device_name
        self.hc3_room_id = hc3_room_id
        self.hc3_room_name = hc3_room_name

    def __repr__(self) -> str:
        return f"DeviceConfig(id={self.id}, ip={self.ip})"
```

Add these fields to `Settings`, after `port`:

```python
    postgres_host: str = Field(default="timescaledb", validation_alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5432, validation_alias="POSTGRES_PORT")
    postgres_user: str = Field(default="postgres", validation_alias="POSTGRES_USER")
    postgres_password: str = Field(default="", validation_alias="POSTGRES_PASSWORD")
    postgres_db: str = Field(default="iot_sensors", validation_alias="POSTGRES_DB")
```

And the DSN property, after `get_device_configs`:

```python
    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest midea-bridge/tests/test_config.py -q`
Expected: PASS — 4 passed

- [ ] **Step 5: Typecheck**

Run: `just typecheck midea-bridge`
Expected: `0 errors`

- [ ] **Step 6: Commit** *(present to the user — do not run)*

```bash
git add midea-bridge/src/config.py midea-bridge/tests/test_config.py
git commit -m "feat(midea-bridge): add Postgres settings and HC3 device mapping"
```

---

### Task 4: Database layer

**Files:**
- Create: `midea-bridge/src/db.py`
- Modify: `midea-bridge/pyproject.toml`
- Test: `midea-bridge/tests/test_db.py`

**Interfaces:**
- Consumes: `config.settings.postgres_dsn` (Task 3).
- Produces:
  - `db.get_pool() -> asyncpg.Pool`
  - `db.close_pool() -> None`
  - `db.ensure_device(conn, device_id: int, device_name: str, device_type: str, room_id: int | None, room_name: str | None) -> None`
  - `db.insert_fact(conn, time: datetime, device_id: int | None, fact_type: str, description: str, metadata: dict[str, object]) -> None`
  - `db.DBConnection` type alias

- [ ] **Step 1: Add the asyncpg dependency**

In `midea-bridge/pyproject.toml`, add to the `dependencies` list (keep it first, matching the alphabetical-ish ordering used by `llm-analyst`):

```toml
    "asyncpg>=0.29,<1",
```

Then relock the workspace:

Run: `uv lock`
Expected: `uv.lock` updates with `midea-bridge` gaining an `asyncpg` edge.

- [ ] **Step 2: Write the failing tests**

Create `midea-bridge/tests/test_db.py`. This uses the duck-typed `_FakeConn` pattern from `llm-analyst/tests/test_db_ab.py` — tests are excluded from pyright precisely so fakes like this are possible:

```python
import json
from datetime import datetime, timezone

from src.db import ensure_device, insert_fact

T0 = datetime(2026, 7, 30, 12, 0, 0, tzinfo=timezone.utc)


class _FakeConn:
    def __init__(self):
        self.executed = []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))


async def test_ensure_device_upserts_on_conflict():
    """Device 109 does not exist in devices, and facts.device_id has an FK to
    it — without this upsert every insert fails."""
    conn = _FakeConn()
    await ensure_device(conn, 109, "Midea A/C", "MISC", 219, "Sufragerie")
    sql, args = conn.executed[0]
    assert "INSERT INTO devices" in sql
    assert "ON CONFLICT (device_id) DO UPDATE" in sql
    assert args == (109, "Midea A/C", "MISC", 219, "Sufragerie")


async def test_insert_fact_serialises_metadata_as_jsonb():
    conn = _FakeConn()
    await insert_fact(conn, T0, 109, "ac_started", "desc", {"mode_name": "cool"})
    sql, args = conn.executed[0]
    assert "INSERT INTO facts" in sql
    assert "$5::jsonb" in sql
    assert args[0] == T0
    assert args[1] == 109
    assert args[2] == "ac_started"
    assert args[3] == "desc"
    assert json.loads(args[4]) == {"mode_name": "cool"}


async def test_insert_fact_accepts_null_device_id():
    conn = _FakeConn()
    await insert_fact(conn, T0, None, "ac_stopped", "desc", {})
    _, args = conn.executed[0]
    assert args[1] is None
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest midea-bridge/tests/test_db.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'src.db'`

- [ ] **Step 4: Write `db.py`**

Create `midea-bridge/src/db.py`:

```python
from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, TypeAlias

import asyncpg
import structlog

from .config import settings

if TYPE_CHECKING:
    from asyncpg import Connection, Record
    from asyncpg.pool import PoolConnectionProxy

    # pool.acquire() hands out a PoolConnectionProxy, which forwards to a real
    # Connection at runtime but is not a subclass of one — so annotating these
    # helpers as Connection rejects every actual caller.
    DBConnection: TypeAlias = Connection[Record] | PoolConnectionProxy[Record]

logger = structlog.get_logger()

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        # Only the poll loop and the command handler write, and both are
        # short-lived — two connections is ample.
        _pool = await asyncpg.create_pool(
            dsn=settings.postgres_dsn, min_size=1, max_size=2,
        )
        logger.info("database_pool_created")
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database_pool_closed")


async def ensure_device(
    conn: DBConnection,
    device_id: int,
    device_name: str,
    device_type: str,
    room_id: int | None,
    room_name: str | None,
) -> None:
    """Register an HC3 device so facts satisfy the devices foreign key.

    Same statement as ingester/src/db.py's upsert_device — the ingester only
    registers devices that publish over MQTT, and the Midea QuickApp parent
    does not.
    """
    await conn.execute(
        """
        INSERT INTO devices (device_id, device_name, device_type, room_id, room_name, first_seen, last_seen)
        VALUES ($1, $2, $3, $4, $5, NOW(), NOW())
        ON CONFLICT (device_id) DO UPDATE SET
            device_name = EXCLUDED.device_name,
            device_type = EXCLUDED.device_type,
            room_id     = EXCLUDED.room_id,
            room_name   = EXCLUDED.room_name,
            last_seen   = NOW()
        """,
        device_id,
        device_name,
        device_type,
        room_id,
        room_name,
    )


async def insert_fact(
    conn: DBConnection,
    time: datetime,
    device_id: int | None,
    fact_type: str,
    description: str,
    metadata: dict[str, object],
) -> None:
    await conn.execute(
        """
        INSERT INTO facts (time, device_id, fact_type, description, metadata)
        VALUES ($1, $2, $3, $4, $5::jsonb)
        """,
        time,
        device_id,
        fact_type,
        description,
        json.dumps(metadata),
    )
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest midea-bridge/tests/test_db.py -q`
Expected: PASS — 3 passed

- [ ] **Step 6: Typecheck**

Run: `just typecheck midea-bridge`
Expected: `0 errors`

- [ ] **Step 7: Commit** *(present to the user — do not run)*

```bash
git add midea-bridge/src/db.py midea-bridge/tests/test_db.py \
        midea-bridge/pyproject.toml uv.lock
git commit -m "feat(midea-bridge): add asyncpg device and fact writes"
```

---

### Task 5: Poller

Ties the pure pieces to I/O: registers HC3 devices, runs the poll loop, persists events.

**Files:**
- Create: `midea-bridge/src/poller.py`
- Test: `midea-bridge/tests/test_poller.py`

**Interfaces:**
- Consumes: `db.get_pool`, `db.ensure_device`, `db.insert_fact` (Task 4); `facts.fact_type`, `facts.describe`, `facts.build_metadata` (Task 2); `SessionTracker.observe` (Task 1); `config.settings`, `config.HC3_DEVICE_TYPE` (Task 3); `device_manager.get_device_ids`, `device_manager.get_state` (existing).
- Produces:
  - `poller.tracker: SessionTracker` — module singleton
  - `poller.register_devices() -> None`
  - `poller.record(state: AcState) -> None`
  - `poller.poll_loop() -> None`

- [ ] **Step 1: Write the failing tests**

Create `midea-bridge/tests/test_poller.py`:

```python
from datetime import datetime, timezone

import pytest

from src import poller
from src.models import AcState


def _state(power: bool, mode: int = 2) -> AcState:
    return AcState(
        device_id=20890720939954,
        power=power,
        mode=mode,
        target_temp=24.0,
        indoor_temp=26.3,
        outdoor_temp=31.0,
        fan_speed=102,
        swing_mode=0,
    )


class _FakeConn:
    def __init__(self):
        self.executed = []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))


class _FakeAcquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


class _FakePool:
    def __init__(self, conn):
        self._conn = conn

    def acquire(self):
        return _FakeAcquire(self._conn)


@pytest.fixture(autouse=True)
def fresh_tracker(monkeypatch):
    """poller.tracker is a module singleton — reset it between tests."""
    from src.session_tracker import SessionTracker

    monkeypatch.setattr(poller, "tracker", SessionTracker())
    monkeypatch.setattr(poller, "_configs", None)


async def test_record_writes_a_fact_on_power_on(monkeypatch):
    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _async(_FakePool(conn)))
    await poller.record(_state(power=False))  # baseline
    await poller.record(_state(power=True))
    assert len(conn.executed) == 1
    sql, args = conn.executed[0]
    assert "INSERT INTO facts" in sql
    assert args[2] == "ac_started"


async def test_record_survives_a_database_failure(monkeypatch):
    """A failed write must not crash the poll loop — the event is dropped."""
    async def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(poller.db, "get_pool", _boom)
    await poller.record(_state(power=False))
    await poller.record(_state(power=True))  # must not raise


async def test_poll_loop_skips_unreachable_devices(monkeypatch):
    """None means unreachable, not off — a network blip must not emit a stop."""
    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _async(_FakePool(conn)))
    monkeypatch.setattr(poller.device_manager, "get_device_ids", lambda: [1])

    states = [_state(power=True), None, None]

    async def _get_state(_device_id):
        return states.pop(0)

    monkeypatch.setattr(poller.device_manager, "get_state", _get_state)
    await poller._poll_once()  # baseline
    await poller._poll_once()
    await poller._poll_once()
    assert conn.executed == []


async def test_register_devices_upserts_mapped_devices_only(monkeypatch):
    import json

    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _async(_FakePool(conn)))
    monkeypatch.setattr(
        poller.settings, "midea_devices",
        json.dumps([
            {"id": 1, "ip": "a", "hc3_device_id": 109, "hc3_room_id": 219,
             "hc3_room_name": "Sufragerie"},
            {"id": 2, "ip": "b"},
        ]),
    )
    await poller.register_devices()
    assert len(conn.executed) == 1
    _, args = conn.executed[0]
    assert args == (109, "Midea A/C", "MISC", 219, "Sufragerie")


def _async(value):
    """Wrap a plain value in an awaitable, for stubbing async functions."""
    async def _inner():
        return value

    return _inner()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest midea-bridge/tests/test_poller.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'src.poller'`

- [ ] **Step 3: Write `poller.py`**

Create `midea-bridge/src/poller.py`:

```python
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import structlog

from . import db, facts
from .config import HC3_DEVICE_TYPE, DeviceConfig, settings
from .device_manager import device_manager
from .models import AcState
from .session_tracker import AcEvent, SessionTracker

logger = structlog.get_logger()

# Module singleton: both the poll loop and the command handler feed the same
# tracker, so a command-triggered transition is not re-emitted by the next poll.
tracker = SessionTracker()

_configs: dict[int, DeviceConfig] | None = None


def _config_for(midea_device_id: int) -> DeviceConfig | None:
    global _configs
    if _configs is None:
        _configs = {cfg.id: cfg for cfg in settings.get_device_configs()}
    return _configs.get(midea_device_id)


async def register_devices() -> None:
    """Upsert HC3 parent devices so facts satisfy the devices foreign key."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        for cfg in settings.get_device_configs():
            if cfg.hc3_device_id is None:
                logger.info("hc3_device_unmapped", midea_device_id=cfg.id)
                continue
            await db.ensure_device(
                conn,
                cfg.hc3_device_id,
                cfg.hc3_device_name,
                HC3_DEVICE_TYPE,
                cfg.hc3_room_id,
                cfg.hc3_room_name,
            )
            logger.info("hc3_device_registered", device_id=cfg.hc3_device_id)


async def record(state: AcState) -> None:
    """Feed a state snapshot to the tracker and persist any resulting facts."""
    for event in tracker.observe(state, datetime.now(timezone.utc)):
        await _write(event)


async def _write(event: AcEvent) -> None:
    cfg = _config_for(event.device_id)
    device_name = cfg.hc3_device_name if cfg else "Midea A/C"
    room_name = (cfg.hc3_room_name if cfg else None) or "unknown"
    try:
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            await db.insert_fact(
                conn,
                event.at,
                cfg.hc3_device_id if cfg else None,
                facts.fact_type(event),
                facts.describe(event, device_name, room_name),
                facts.build_metadata(event),
            )
        logger.info(
            "ac_fact_written",
            event=event.event,
            reason=event.reason,
            mode=event.mode_name,
        )
    except Exception as exc:
        # Matches device_manager's failure handling: log and carry on. The event
        # is lost rather than retried — a crashed poll loop would lose every
        # future event instead of just this one.
        logger.error("ac_fact_write_failed", error=str(exc), event=event.event)


async def _poll_once() -> None:
    for device_id in device_manager.get_device_ids():
        state = await device_manager.get_state(device_id)
        if state is None:
            # Unreachable, not off. Skipping leaves the session open so a
            # network blip is never recorded as a stop.
            logger.debug("poll_skipped_unreachable", device_id=device_id)
            continue
        await record(state)


async def poll_loop() -> None:
    while True:
        try:
            await _poll_once()
        except Exception as exc:
            logger.error("poll_cycle_failed", error=str(exc))
        await asyncio.sleep(settings.midea_poll_interval)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest midea-bridge/tests/test_poller.py -q`
Expected: PASS — 4 passed

- [ ] **Step 5: Typecheck**

Run: `just typecheck midea-bridge`
Expected: `0 errors`

- [ ] **Step 6: Commit** *(present to the user — do not run)*

```bash
git add midea-bridge/src/poller.py midea-bridge/tests/test_poller.py
git commit -m "feat(midea-bridge): poll A/C state and persist session facts"
```

---

### Task 6: Wire up the service, deploy, and verify

**Files:**
- Modify: `midea-bridge/src/main.py:27-35` (lifespan), `:59-74` (send_command)
- Modify: `k8s/midea-bridge.yaml:25-35`
- Modify: `midea-bridge/README.md`
- Modify: `iot-secrets` (cluster, via `k8s/secrets.yaml`)

**Interfaces:**
- Consumes: `poller.register_devices`, `poller.record`, `poller.poll_loop` (Task 5); `db.close_pool` (Task 4).
- Produces: nothing consumed by later tasks — this is the final integration.

- [ ] **Step 1: Update `main.py`**

Replace the imports and lifespan block (`midea-bridge/src/main.py:12-35`):

```python
from . import db, poller
from .config import settings
from .device_manager import device_manager
from .models import AcState, CommandRequest, CommandResponse
```

```python
async def _startup() -> None:
    await device_manager.init_devices()
    try:
        await poller.register_devices()
    except Exception as exc:
        # A registration failure must not stop the bridge serving HC3 — facts
        # for unmapped devices simply fall back to device_id NULL.
        logger.error("hc3_device_registration_failed", error=str(exc))
    await poller.poll_loop()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    task = asyncio.create_task(_startup())
    logger.info("midea_bridge_started", status="initializing_devices")
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await db.close_pool()
    logger.info("midea_bridge_stopping")
```

In the `send_command` handler, feed the resulting state to the tracker so an HC3-initiated power-on registers immediately rather than up to 60s later. Replace the `try` body:

```python
    try:
        state = await device_manager.send_command(
            device_id,
            power=cmd.power,
            mode=cmd.mode,
            target_temp=cmd.target_temp,
            fan_speed=cmd.fan_speed,
            swing_mode=cmd.swing_mode,
        )
        if state is not None:
            await poller.record(state)
        return CommandResponse(success=True, state=state)
    except Exception as exc:
        return CommandResponse(success=False, error=str(exc))
```

- [ ] **Step 2: Run the full test suite and typecheck**

Run: `uv run pytest midea-bridge/tests -q`
Expected: PASS — 27 passed

Run: `just typecheck`
Expected: `0 errors` repo-wide

- [ ] **Step 3: Add Postgres env to the manifest**

In `k8s/midea-bridge.yaml`, append to the `env:` list (after `MIDEA_POLL_INTERVAL`), matching `k8s/llm-analyst.yaml:94-119`:

```yaml
            - name: POSTGRES_HOST
              valueFrom:
                secretKeyRef:
                  name: iot-secrets
                  key: POSTGRES_HOST
            - name: POSTGRES_PORT
              valueFrom:
                secretKeyRef:
                  name: iot-secrets
                  key: POSTGRES_PORT
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: iot-secrets
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: iot-secrets
                  key: POSTGRES_PASSWORD
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: iot-secrets
                  key: POSTGRES_DB
```

Memory limit stays at 64Mi: asyncpg with a 2-connection pool adds roughly 5–8 MiB. If the pod OOMs after deploy, raise `limits.memory` to 96Mi.

- [ ] **Step 4: Add the HC3 mapping to the secret**

`MIDEA_DEVICES` currently holds one entry with `id`, `ip`, `token`, `key`. Add three fields, preserving the existing token and key:

```json
[{"id": 20890720939954, "ip": "192.168.0.217", "token": "<existing>", "key": "<existing>",
  "hc3_device_id": 109, "hc3_room_id": 219, "hc3_room_name": "Sufragerie"}]
```

Update `k8s/secrets.yaml` (gitignored) and `k8s/secrets.yaml.example` (the example uses placeholder credentials). Apply with `just secrets`.

Verify the deployed value parses and carries the mapping:

Run:
```bash
kubectl -n iot get secret iot-secrets -o jsonpath='{.data.MIDEA_DEVICES}' | base64 -d \
  | python3 -c "import json,sys; print([e.get('hc3_device_id') for e in json.load(sys.stdin)])"
```
Expected: `[109]`

- [ ] **Step 5: Update the README**

In `midea-bridge/README.md`, document:
- The session-fact path: what `ac_started` / `ac_stopped` mean, the three transitions, and the metadata fields.
- Why facts anchor to HC3 device 109 rather than the Midea LAN id (integer overflow, absent from `devices`).
- Why the bridge registers device 109 itself (the ingester only registers devices that publish over MQTT).
- The new `POSTGRES_*` env vars and the `hc3_*` fields in `MIDEA_DEVICES`.
- That `MIDEA_POLL_INTERVAL` is now live rather than reserved, and sets detection granularity.

- [ ] **Step 6: Build and deploy**

Run: `just build-deploy midea-bridge`
Expected: image builds, pushes, and the pod reaches Running.

Run: `just logs midea-bridge`
Expected: `devices_initialized`, then `database_pool_created`, then `hc3_device_registered device_id=109`.

- [ ] **Step 7: Verify device registration landed**

Run:
```bash
kubectl -n iot exec statefulset/timescaledb -- psql -U iot_admin -d iot_sensors -c \
  "SELECT device_id, device_name, device_type, room_name FROM devices WHERE device_id = 109;"
```
Expected: one row — `109 | Midea A/C | MISC | Sufragerie`

- [ ] **Step 8: Verify facts end to end**

Turn the A/C on, wait for one poll cycle (up to 60s), then change its mode, then turn it off.

Run:
```bash
kubectl -n iot exec statefulset/timescaledb -- psql -U iot_admin -d iot_sensors -c \
  "SELECT time, fact_type, description, metadata->>'reason' AS reason,
          metadata->>'duration_seconds' AS secs
   FROM facts WHERE fact_type IN ('ac_started','ac_stopped')
   ORDER BY time DESC LIMIT 10;"
```

Expected: an `ac_started` (`power_on`), an `ac_stopped` + `ac_started` pair (`mode_change`), and an `ac_stopped` (`power_off`) with a non-null `secs`. Descriptions read like
`Midea A/C (Sufragerie): A/C started — cool, setpoint 24.0°C, fan auto`.

Confirm no duplicates: leave the unit untouched for three minutes and re-run the query. The count must not change — steady state emits nothing.

- [ ] **Step 9: Commit** *(present to the user — do not run)*

```bash
git add midea-bridge/src/main.py midea-bridge/README.md k8s/midea-bridge.yaml \
        k8s/secrets.yaml.example
git commit -m "feat(midea-bridge): wire A/C session facts into the service"
```

---

## Post-Implementation

Update `CLAUDE.md`:
- Architecture diagram: add `Midea Bridge ──▶ TimescaleDB (facts)`.
- Key Design Decisions: a bullet on why the bridge writes facts directly rather than through the fact engine (the cooldown/lookback model cannot express events), and why it registers device 109 itself.
- Environment Variables: `POSTGRES_*` for midea-bridge; note `MIDEA_POLL_INTERVAL` is no longer reserved.
- Database Schema: note `ac_started` / `ac_stopped` as fact types written by midea-bridge.
