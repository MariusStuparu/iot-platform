# Midea A/C Settings-Change Facts — Design

**Date:** 2026-07-30
**Status:** Approved, ready for implementation planning
**Builds on:** `2026-07-30-midea-ac-session-facts-design.md` (deployed and verified in production)

## Goal

Emit a fact when the A/C's target temperature or fan speed changes mid-session, and give
co-timed facts deterministic ordering.

## Background

The deployed session-fact feature splits sessions on power and mode only. Setpoint and fan
speed are recorded as whatever they were at the instant of a start or stop, so a change
between those moments leaves no trace. `SessionTracker` already observes both values on
every cycle — it simply does not remember them between observations.

Separately, the session-fact final review flagged (and deferred) that a mode change's
`ac_stopped` and `ac_started` share an identical `time`: `record()` passes one
`datetime.now()` to both. `llm-analyst/src/db.py` orders with `ORDER BY f.time DESC`, so a
digest can present "started heat" before "stopped cool". Adding a third fact type that can
coincide with a mode change makes the ambiguity more visible, so it is fixed here.

## Emit rule

While powered on at an unchanged mode, if `target_temp` or `fan_speed` differs from the
value stored in the session, emit one `ac_settings_changed` and update the session in
place. `started_at` is preserved — a settings change does not split a session, so a later
stop still reports the whole run in `duration_seconds`.

Two cases deliberately emit nothing:

- **Powered off.** The session-fact spec already states that mode is only meaningful while
  running; setpoint and fan follow the same rule. Dialling in 21 °C before switching on
  produces no fact — the subsequent `ac_started` reports it.
- **Same observation as a mode change.** The `ac_stopped` / `ac_started` pair already
  carries the new setpoint and fan speed, so a third fact would be redundant.

Combined with the 60-second poll interval, this bounds volume at roughly one fact per
minute from polling. The HC3 command path feeds the tracker immediately, so a scene setting
mode, temperature and fan in three separate calls can emit up to three facts.

## Fact shape

`fact_type` is `ac_settings_changed`. The description names only the clauses that changed:

```
Midea A/C (Sufragerie): setpoint 23.0 → 21.0°C, fan auto → low
Midea A/C (Sufragerie): setpoint 23.0 → 21.0°C
Midea A/C (Sufragerie): fan auto → low
```

Metadata carries the existing fields plus three new ones:

```json
{
  "source": "midea-bridge",
  "midea_device_id": 20890720939954,
  "event": "settings_change",
  "reason": "settings_change",
  "changed": ["target_temp", "fan_speed"],
  "target_temp": 21.0,
  "target_temp_previous": 23.0,
  "fan_speed": 40,
  "fan_speed_name": "low",
  "fan_speed_previous": 102,
  "fan_speed_name_previous": "auto",
  "mode": 2,
  "mode_name": "cool",
  "indoor_temp": 24.5,
  "outdoor_temp": 30.5,
  "duration_seconds": null
}
```

`metadata->'changed' ? 'target_temp'` is the query for setpoint changes alone.

## AcEvent changes

`AcEvent` gains three fields, all inert on starts and stops so existing facts are
byte-identical to what production writes today:

| Field | Type | Starts / stops | Settings changes |
|---|---|---|---|
| `changed` | `tuple[str, ...]` | `()` | `("target_temp",)`, `("fan_speed",)`, or both |
| `target_temp_previous` | `float \| None` | `None` | prior value when `target_temp` changed |
| `fan_speed_previous` | `int \| None` | `None` | prior value when `fan_speed` changed |

`event` and `reason` are both `"settings_change"`. `duration_seconds` stays `None` — the
session has not ended.

Ordering within `changed` is fixed as `target_temp` before `fan_speed`, so the description
and the array are stable and assertable.

`build_metadata()` keeps its fixed-key shape: every key is always present, `null` when not
applicable. `changed` is serialised as a JSON array via `list(event.changed)` — it is a
tuple on `AcEvent` only so the dataclass stays frozen and hashable. `fan_speed_name_previous`
is derived inside `build_metadata()` by passing `fan_speed_previous` through
`models.fan_speed_name()`; it is not a field on `AcEvent`. So the metadata gains four keys
(`changed`, `target_temp_previous`, `fan_speed_previous`, `fan_speed_name_previous`) against
`AcEvent`'s three new fields, taking the documented key count from 12 to 16.

## Timestamp ordering

`observe()` assigns the *i*-th event in its returned list a timestamp of
`now + i microseconds`. A mode change's `ac_stopped` keeps `now`; its `ac_started` gets
`now + 1 µs`. Single-event returns are unchanged at `now`.

Placing this in the tracker rather than in `poller.record()` keeps ordering a property of
the pure, synchronous, fully-tested layer, and leaves `record()` a plain loop. The shift is
invisible to `duration_seconds`, which is whole seconds.

This does not require any consumer change, but `ORDER BY time, id` remains the more robust
form for anything reading facts.

## Components

- **`midea-bridge/src/session_tracker.py`** — `_Session` gains `target_temp: float` and
  `fan_speed: int`; every construction site sets them. `observe()` gains the settings
  branch between the mode-change check and the no-op return, and applies the microsecond
  offset to its returned list. New `_settings_change()` builder alongside `_start`/`_stop`.
- **`midea-bridge/src/facts.py`** — `fact_type()` maps `"settings_change"` to
  `ac_settings_changed`; `describe()` gains a third branch; `build_metadata()` adds
  `changed`, `target_temp_previous`, `fan_speed_previous`, `fan_speed_name_previous`.

`poller.py`, `db.py`, `config.py`, `main.py`, and the Kubernetes manifest are untouched — a
settings event flows through the identical write path as a start or stop.

## Testing

Both changed files are pure and synchronous, so every case tests without mocks or a
database:

- setpoint alone → one fact, `changed == ("target_temp",)`, correct previous value
- fan alone → one fact, `changed == ("fan_speed",)`
- both at once → one fact, `changed == ("target_temp", "fan_speed")`, both previous values
- neither → no fact
- change while powered off → no fact
- change coinciding with a mode change → exactly two facts (stop, start), no settings fact
- a settings change then a stop → `duration_seconds` spans the whole session, proving
  `started_at` was preserved
- first observation after restart with any values → no fact (baseline unchanged)
- microsecond offset: a mode-change pair has strictly increasing `at`; a single-event
  return is exactly `now`
- `describe()` for each of the three `changed` combinations
- `build_metadata()` for a settings change carries all previous-value keys, and for a
  start/stop carries `changed == []` with `None` previous values

## Out of scope

The other deferred minors from the session-fact review stay deferred: `ensure_device`
overwriting `devices` metadata it does not own; a mode-change stop reporting the ended mode
alongside the new setpoint (spec-conformant by design); A/C facts entering the LLM analyst's
Sufragerie room digest. The pytest cross-service collection collision is likewise separate.
