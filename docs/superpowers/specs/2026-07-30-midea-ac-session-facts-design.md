# Midea A/C Session Facts — Design

**Date:** 2026-07-30
**Status:** Approved, ready for implementation planning

## Goal

Write a fact to the database every time the Midea air conditioner starts or stops,
capturing the operating mode, target temperature, and fan speed at that moment.

## Background

### The settings never reach the database

`FibaroMideaIntegration.lua` calls `updateProperty` for `thermostatMode`,
`thermostatSetpoint`, `heatingThermostatSetpoint`, `thermostatOperatingState`, and
`thermostatFanMode` (lines 246–271). All five are listed in `TRACKED_PROPERTIES` in
`FibaroMQTTBridge.lua` (lines 86–92), so the MQTT path *appears* wired up.

It is not. Querying the live database:

```
device 110 "TEMP midea", last 30 days:            property = value only (402 rows)
thermostatMode / OperatingState / FanMode /
  thermostatSetpoint, all devices, last 7 days:   0 rows
```

The cause is documented in the QuickApp itself (`FibaroMideaIntegration.lua:116`):
*"com.fibaro.thermostat cannot be created as a child device on HC3"*. The child is a
`com.fibaro.temperatureSensor`, and HC3 does not persist thermostat properties on a
device type whose schema does not declare them. They never appear in
`api.get("/devices")`, so the bridge's change-detection loop (`pollDevices`, line 324)
has nothing to publish.

Consequence: this is a **data-path problem, not a rules problem**. No fact rule can be
written against data that does not exist.

### The fact engine cannot express start/stop

`api/app/services/fact_engine.py` re-scans a lookback window each cycle and fires on rows
matching a threshold, with a per-device cooldown (lines 165–172, 259–260). This models
"a condition holds", not "an event occurred". For start/stop semantics it fails in both
directions:

- With a cooldown, an `off→on` at 10:00 followed by `cool→heat` at 10:02 **silently drops
  the second fact** — same `device_id`, still cooling down.
- With `cooldown_seconds: 0`, the same transition **re-fires every cycle** until it slides
  out of the lookback window.

No configuration of the existing engine produces correct event semantics.

### Facts already have multiple writers

`facts.device_id` is nullable with an FK to `devices`. `llm-analyst/src/db.py:50` inserts
rows directly via a six-line `insert_fact()`; `ml-analyst` does the same. A service
writing its own facts is an established convention in this codebase, not a workaround.

## Approach

The Midea bridge polls its units, detects transitions in memory, and writes facts
directly — mirroring the `llm-analyst` pattern.

Considered and rejected:

- **Bridge → MQTT → ingester → `sensor_readings` → SQL view → fact rule.** The canonical
  platform pattern, and it would make A/C state queryable time-series data. Rejected
  because it requires a `LAG()`-over-long-format pivot of four properties into one row,
  and still inherits the cooldown flaw above — it is the elaborate version of the
  approach that is incorrect.
- **Both.** Deferred. The MQTT ingestion half can be added later as a purely additive
  change without redoing any of this work.

## Session semantics

A session is a contiguous stretch of `power = on` at a constant `mode`.

| Transition            | Emits                                                        |
|-----------------------|--------------------------------------------------------------|
| off → on              | `ac_started` (reason `power_on`)                             |
| on → off              | `ac_stopped` (reason `power_off`)                            |
| on, mode A → mode B   | `ac_stopped` (A, reason `mode_change`) then `ac_started` (B) |

Target-temperature and fan-speed changes do **not** split a session. They are recorded as
whatever they were at the instant of a fact.

`mode` is only meaningful while powered on. A mode change observed while `power = off`
emits nothing, and the tracker holds no session in that state — the mode is read fresh at
the next `off → on` transition.

## Fact shape

`fact_type` is `ac_started` or `ac_stopped`.

Description:

```
Midea A/C (Sufragerie): A/C started — cool, setpoint 24.0°C, fan auto
Midea A/C (Sufragerie): A/C stopped — was cool, setpoint 24.0°C, fan auto, ran 47 min
```

Metadata:

```json
{
  "source": "midea-bridge",
  "midea_device_id": 20890720939954,
  "event": "start",
  "reason": "power_on",
  "mode": 2,
  "mode_name": "cool",
  "target_temp": 24.0,
  "fan_speed": 102,
  "fan_speed_name": "auto",
  "indoor_temp": 26.3,
  "outdoor_temp": 31.0,
  "duration_seconds": null
}
```

`duration_seconds` is populated on `ac_stopped` only, and is `null` when the session start
is unknown (see *Bridge restart* below). `mode_name` and `fan_speed_name` come from the
existing `AcState` properties (`midea-bridge/src/models.py:19-29`).

## Device registration

Facts anchor to HC3 device **109 "Midea A/C"** — the Midea Bridge QuickApp parent. Devices
110/111 are the A/C's temperature and humidity sensors, not the unit itself.

Device 109 does not currently exist in `devices`, and `facts.device_id` has an FK to it, so
an insert would be rejected. The bridge upserts it at startup using the same
`ON CONFLICT DO UPDATE` statement as `ingester/src/db.py:51`:

| Column        | Value        |
|---------------|--------------|
| `device_id`   | 109          |
| `device_name` | `Midea A/C`  |
| `device_type` | `MISC`       |
| `room_id`     | 219          |
| `room_name`   | `Sufragerie` |

Precedent: device 99 "Tado® Thermostat" is a QuickApp parent registered as `MISC` in the
same room.

The HC3 id is supplied by a new optional `hc3_device_id` field on `MIDEA_DEVICES` JSON
entries, so nothing is hardcoded. A device configured without it writes
`device_id = NULL`.

## Components

New and modified files under `midea-bridge/`:

- **`src/session_tracker.py`** (new) — pure, **synchronous** `observe(state, now) -> list[AcEvent]`.
  No I/O, no awaits. Synchronicity is load-bearing: it cannot interleave with itself on the
  event loop, so transition detection needs no locking. Holds `dict[int, Session]` of
  `(mode, started_at)`.
- **`src/db.py`** (new) — asyncpg pool, `ensure_device()`, `insert_fact()`. Closely mirrors
  `llm-analyst/src/db.py:50-67`.
- **`src/poller.py`** (new) — background loop on `MIDEA_POLL_INTERVAL`, calling
  `device_manager.get_state()`, feeding the tracker, writing resulting facts.
- **`src/config.py`** — add `POSTGRES_*` settings and `hc3_device_id` on `DeviceConfig`.
- **`src/main.py`** — start the poll task in `lifespan`; feed `send_command()` results to
  the tracker so an HC3-initiated power-on registers immediately rather than up to 60s later.
- **`pyproject.toml`** — add `asyncpg`; add the `[tool.pytest.ini_options]` block used by
  `llm-analyst`.
- **`README.md`** — document the new fact path and environment variables.
- **`k8s/midea-bridge.yaml`** — `POSTGRES_*` env from `iot-secrets`.

`MIDEA_POLL_INTERVAL` already exists in `config.py` and the manifest, documented as
"reserved for future use", and is already set to `60` in `iot-secrets`. No value change is
needed; it simply stops being ignored.

The poller calls `device_manager.get_state()`, which takes the existing per-device lock, so
it cannot race with HC3-triggered reads or commands.

## Error handling

Three cases that would otherwise fabricate facts:

- **Device unreachable** (`get_state()` returns `None`) — skip the cycle and leave the
  session open. A network blip must never be recorded as a stop.
- **Bridge restart** — in-memory session state is lost, so the first observation per device
  establishes a baseline **without emitting**, the same technique used by
  `FibaroMQTTBridge.lua:336-338` (*"first poll: record baseline without publishing"*).
  Accepted cost: a start occurring precisely during a restart is missed, and the first stop
  after a restart has `duration_seconds: null`.
- **DB write failure** — log and continue, matching how `device_manager` handles refresh
  failures. The event is lost rather than retried.

## Trade-offs accepted

- **LAN poll traffic to the unit roughly doubles.** HC3 already polls every 30s; the bridge
  adds its own 60s loop. A dedicated loop was chosen over piggybacking on HC3's polls so
  that fact generation does not inherit HC3 as a single point of failure.
- **Detection granularity is 60s.** A start and stop inside the same 60s window collapses to
  no event. Acceptable for an air conditioner.
- **No time-series history of A/C state.** Only facts are written (90-day retention). Adding
  the MQTT ingestion path later would provide this.

## Testing

`midea-bridge` has no tests today; `llm-analyst` and `api` do. Because the tracker is pure
and synchronous, it tests without mocks or a database:

- off → on emits one `ac_started`
- on → off emits one `ac_stopped` with correct `duration_seconds`
- mode change emits `ac_stopped` then `ac_started`, in that order
- steady state emits nothing
- unreachable gap (`None`) leaves the session open and emits nothing
- first observation after restart emits nothing
- first stop after restart has `duration_seconds: null`

Description formatting and metadata construction are tested separately, as they are also
pure functions.
