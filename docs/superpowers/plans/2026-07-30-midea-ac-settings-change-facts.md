# Midea A/C Settings-Change Facts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Emit an `ac_settings_changed` fact when the A/C's target temperature or fan speed changes mid-session, and give co-emitted facts strictly increasing timestamps so consumers ordering by `time` get a deterministic sequence.

**Architecture:** Both changes land in the two pure, synchronous modules of `midea-bridge` — `session_tracker.py` (state and emit rule) and `facts.py` (formatting). `_Session` starts remembering `target_temp` and `fan_speed`; `observe()` gains a settings branch and applies a per-index microsecond offset to its returned list. The write path (`poller.py`, `db.py`), config, and the Kubernetes manifest are untouched: a settings event flows through the identical code as a start or stop.

**Tech Stack:** Python 3.14, frozen slots dataclasses, `dataclasses.replace`, pytest.

**Spec:** `docs/superpowers/specs/2026-07-30-midea-ac-settings-change-facts-design.md`

## Global Constraints

- **Never run git commands.** The user handles all git operations on this machine (global CLAUDE.md). Commit steps state what to stage and the message to use — present them, do not execute them.
- **Do not build, push, or deploy.** No `just build-deploy`, no `docker`, no mutating `kubectl`. The service is live in production; deployment is the user's call.
- Python 3.14, type hints on all signatures, relative imports, `from __future__ import annotations` at the top of both files (already present).
- `just typecheck` must stay at **0 errors** repo-wide.
- Run tests with `uv run pytest midea-bridge/tests -q` from the repo root. **48 tests pass today** — that number must only grow.
- `SessionTracker.observe()` must remain **synchronous**. It performs no I/O, so it cannot interleave with itself on the event loop and needs no locking, even though the poll loop and the command handler both feed it. Do not make it `async`.
- Existing `ac_started` / `ac_stopped` facts are **live in production**. Their description strings and their existing 12 metadata keys must not change — only new keys are added.
- Ordering within `changed` is fixed as `target_temp` before `fan_speed`.
- Description strings are user-visible and asserted character-for-character, including the em-dash `—`, the arrow `→`, and the degree sign `°C`.

---

## File Structure

| File | Responsibility | Change |
|---|---|---|
| `midea-bridge/src/session_tracker.py` | Transition detection, session state | `AcEvent` gains 3 fields; `_Session` gains 2; `observe()` splits into `_observe()` + `_offset()`; new `_settings_change()` and `_session()` helpers |
| `midea-bridge/tests/test_session_tracker.py` | Tracker tests | +9 tests |
| `midea-bridge/src/facts.py` | Fact formatting | `fact_type()` third branch; `describe()` third branch + `_changes_text()`; `build_metadata()` +4 keys |
| `midea-bridge/tests/test_facts.py` | Formatting tests | +6 tests |

Everything else is untouched.

---

### Task 1: Session state, settings branch, and timestamp offset

**Files:**
- Modify: `midea-bridge/src/session_tracker.py`
- Test: `midea-bridge/tests/test_session_tracker.py`

**Interfaces:**
- Consumes: `models.AcState`, `models.mode_name()`, `models.fan_speed_name()` (existing).
- Produces:
  - `AcEvent` gains `changed: tuple[str, ...] = ()`, `target_temp_previous: float | None = None`, `fan_speed_previous: int | None = None`
  - A settings event has `event == "settings_change"` and `reason == "settings_change"`
  - `SessionTracker.observe(state, now) -> list[AcEvent]` — unchanged signature, still synchronous, now assigns the *i*-th returned event `now + i microseconds`

- [ ] **Step 1: Write the failing tests**

Append to `midea-bridge/tests/test_session_tracker.py`. The existing `_state()` helper already takes `target_temp` and `fan_speed`; reuse it.

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest midea-bridge/tests/test_session_tracker.py -q`
Expected: FAIL — `TypeError: AcEvent.__init__() got an unexpected keyword argument 'changed'` or `AttributeError: 'AcEvent' object has no attribute 'changed'`

- [ ] **Step 3: Extend the dataclasses**

In `midea-bridge/src/session_tracker.py`, add the import and extend both dataclasses.

Change the imports at the top:

```python
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
```

Append three defaulted fields to `AcEvent`, after `duration_seconds`:

```python
    duration_seconds: int | None  # stops only; None when the start is unknown
    # Settings changes only. Defaulted so starts and stops construct unchanged.
    changed: tuple[str, ...] = ()  # ("target_temp",), ("fan_speed",), or both
    target_temp_previous: float | None = None
    fan_speed_previous: int | None = None
```

Extend `_Session` so a session remembers the settings it is running with:

```python
@dataclass(frozen=True, slots=True)
class _Session:
    mode: int
    started_at: datetime | None  # None => the session began before this process did
    target_temp: float
    fan_speed: int
```

- [ ] **Step 4: Rewrite `observe()` as `_observe()` plus the offset wrapper**

Update the class docstring's second paragraph — setpoint and fan changes still do not split a session, but they are no longer silent:

```python
    """Detects A/C start/stop transitions from a stream of state snapshots.

    A session is a contiguous stretch of power=on at a constant mode. Setpoint
    and fan-speed changes do not split one — they emit a settings_change event
    and the session continues with its original started_at.

    observe() is deliberately synchronous. It performs no I/O, so it cannot be
    interleaved with itself on the event loop and needs no locking, even though
    both the poll loop and the command handler feed it.
    """
```

Replace the whole `observe()` method with these four methods:

```python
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
```

- [ ] **Step 5: Add the `_settings_change` builder**

Add alongside the existing `_start` and `_stop` static methods:

```python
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
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest midea-bridge/tests -q`
Expected: PASS — 57 passed (48 existing + 9 new)

- [ ] **Step 7: Typecheck**

Run: `just typecheck`
Expected: `0 errors, 0 warnings, 0 informations`

- [ ] **Step 8: Commit** *(present to the user — do not run)*

```bash
git add midea-bridge/src/session_tracker.py midea-bridge/tests/test_session_tracker.py
git commit -m "feat(midea-bridge): detect A/C setpoint and fan-speed changes"
```

---

### Task 2: Fact formatting for settings changes

**Files:**
- Modify: `midea-bridge/src/facts.py`
- Test: `midea-bridge/tests/test_facts.py`

**Interfaces:**
- Consumes: `AcEvent` with `changed: tuple[str, ...]`, `target_temp_previous: float | None`, `fan_speed_previous: int | None`, and `event == "settings_change"` (Task 1); `models.fan_speed_name()`.
- Produces: `fact_type()` returns `"ac_settings_changed"`; `describe()` renders change clauses; `build_metadata()` returns 16 keys.

- [ ] **Step 1: Write the failing tests**

Append to `midea-bridge/tests/test_facts.py`. Add a dedicated helper rather than changing the existing `_event()` — the current tests assert live production formats and must keep passing untouched.

```python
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
```

The helper uses `fan_speed_name`, so extend the test file's import line to:

```python
from src.models import fan_speed_name
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest midea-bridge/tests/test_facts.py -q`
Expected: FAIL — `assert 'ac_stopped' == 'ac_settings_changed'` on `test_fact_type_maps_settings_change`

- [ ] **Step 3: Update `fact_type()`**

In `midea-bridge/src/facts.py`, replace the one-line body. The old `"ac_started" if … else "ac_stopped"` would silently label a settings change as a stop:

```python
def fact_type(event: AcEvent) -> str:
    if event.event == "start":
        return "ac_started"
    if event.event == "stop":
        return "ac_stopped"
    return "ac_settings_changed"
```

- [ ] **Step 4: Add the settings branch to `describe()`**

Add the import at the top of `facts.py`:

```python
from .models import fan_speed_name
```

Add the early return as the first statement of `describe()`, before `settings_text` is built:

```python
def describe(event: AcEvent, device_name: str, room_name: str) -> str:
    if event.event == "settings_change":
        return f"{device_name} ({room_name}): {_changes_text(event)}"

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
```

- [ ] **Step 5: Add the four metadata keys**

Append to the dict returned by `build_metadata()`, after `duration_seconds`:

```python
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
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest midea-bridge/tests -q`
Expected: PASS — 63 passed (57 after Task 1 + 6 new)

- [ ] **Step 7: Typecheck**

Run: `just typecheck`
Expected: `0 errors, 0 warnings, 0 informations`

- [ ] **Step 8: Update the documentation**

In `midea-bridge/README.md`, extend the session-facts section: add `ac_settings_changed` beside `ac_started` / `ac_stopped`, give the three description forms, list the four new metadata keys, and state the two suppression rules (nothing while powered off; nothing when a mode change already carries the new values). Note that a settings change does not split a session.

In `CLAUDE.md`, update two places:
- The architecture diagram line `└──▶ TimescaleDB (facts: ac_started / ac_stopped)` becomes `└──▶ TimescaleDB (facts: ac_started / ac_stopped / ac_settings_changed)`.
- The Database Schema **facts** bullet, which currently names `ac_started`/`ac_stopped` as midea-bridge's fact types — add `ac_settings_changed`.

- [ ] **Step 9: Commit** *(present to the user — do not run)*

```bash
git add midea-bridge/src/facts.py midea-bridge/tests/test_facts.py \
        midea-bridge/README.md CLAUDE.md
git commit -m "feat(midea-bridge): emit ac_settings_changed facts"
```

---

## Deploying

No manifest or secret change is needed — this is a code-only change to a running service. After the user commits:

```bash
just build-deploy midea-bridge
```

Verify by changing the setpoint on the A/C while it is running, waiting one poll cycle (60s), then:

```bash
kubectl -n iot exec statefulset/timescaledb -- psql -U iot_admin -d iot_sensors -c \
  "SELECT time, fact_type, description, metadata->>'changed' AS changed
   FROM facts WHERE fact_type = 'ac_settings_changed'
   ORDER BY time DESC LIMIT 10;"
```

Confirm a mode change still produces exactly two facts with distinct timestamps:

```bash
kubectl -n iot exec statefulset/timescaledb -- psql -U iot_admin -d iot_sensors -c \
  "SELECT time, fact_type, metadata->>'reason' AS reason FROM facts
   WHERE fact_type LIKE 'ac_%' AND metadata->>'reason' = 'mode_change'
   ORDER BY time DESC LIMIT 4;"
```
