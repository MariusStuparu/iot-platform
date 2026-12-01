# Automatic A/C Cooling Scene — Design

**Date:** 2026-07-31
**Status:** Approved, implemented

## Goal

Turn the existing "cool when it's hot" HC3 block scene into a duty-cycled automation:

1. Start the Midea A/C at a configurable setpoint when the room has been hot for 10 minutes.
2. Run for a configurable window (default 30 minutes), then stop.
3. Refuse to start again until a configurable cooldown (default 15 minutes) has elapsed.
4. Only start when the HC3 global variable `AC_AUTOMATIC` is true.

## Background

### The starting point

The existing scene declaration triggers when device 127 (Tado thermostat temperature) has
read ≥26°C for 600s **and** device 147 (WS90 apparent temperature) reads ≥26°C, joined with
`operator = "all"`. Its actions are:

```lua
hub.call(109, 'setCoolingThermostatSetpoint', 22.5)
hub.call(109, 'setThermostatMode', "Cool")
```

### The setpoint call is a no-op

`fibaro.call` on a QuickApp dispatches to a Lua method of exactly that name.
`FibaroMideaIntegration.lua` defines `setThermostatSetpoint` (line 317) but **no**
`setCoolingThermostatSetpoint`. HC3 logs an unknown-method warning and skips it, so the A/C
starts on whatever setpoint it last held — 22.5°C is never applied.

`FibaroTadoThermostatIntegration.lua:437` shows the intended pattern: an explicit
`setHeatingThermostatSetpoint` alias forwarding to `setThermostatSetpoint`. The Midea
QuickApp has no such aliases.

### Two commands are two LAN exchanges

`setThermostatMode("Cool")` sends `{power=true, mode=2}` and `setThermostatSetpoint(t)`
sends `{target_temp=t}` — two separate POSTs to the bridge, each acquiring the per-device
`asyncio.Lock` in `device_manager.send_command()` (`midea-bridge/src/device_manager.py:123`)
and each triggering its own `apply()` + `refresh()` round trip to the unit.

`send_command` already accepts all fields at once and calls `apply()` exactly once
(`device_manager.py:117-157`), so a combined command is one lock acquisition, one LAN
exchange, and one clean `SessionTracker` observation instead of an ambiguous interleave.

### Conditions gate the scene body, not just the trigger

In an HC3 block scene, `operator = "all"` means the body runs only when a trigger event
fires **and** every condition currently evaluates true. The moment device 127 drops below
26°C, the scene stops executing entirely. Any stop logic that depends on being re-triggered
therefore cannot fire exactly when it is most needed. This shapes the whole state design
below.

### Global variables are already an observable channel

`FibaroMQTTBridge.lua:506` (`pollGlobalVariables`) polls **all** HC3 global variables and
publishes every change to `fibaro/system/variables/{name}`, which the ingester upserts into
the `global_variables` table. State stored in GVs is therefore automatically visible in the
platform database — a free audit trail for this automation, at the cost of a handful of
MQTT messages per duty cycle.

## Approach

A single Lua scene keeps its authoritative state in HC3 global variables, and uses an
in-instance repeating timer only as a precision optimization.

**Every decision is reconstructible from the global variables alone.** The timer makes
stops punctual; the GVs make them correct. After an HC3 reboot destroys all pending timers,
the next trigger reads the timestamps and does the right thing.

Considered and rejected:

- **`fibaro.setTimeout` as the only mechanism.** Simplest to read, but a pending timer dies
  with its scene instance. A reboot at minute 12 leaves the A/C running with nothing
  scheduled to stop it, and the cooldown needs a persistent store regardless.
- **Two scenes (start + stop).** Cleanly separated, but doubles the artifacts to maintain
  and the stop scene needs identical timestamp bookkeeping.
- **A periodic (cron) scene trigger.** Maximally robust, but fires ~1440×/day to cover a
  handful of duty cycles.
- **Moving the ≥26°C thresholds and the 600s duration into Lua.** Would close the reboot gap
  described under *Trade-offs accepted* completely, but requires re-implementing the
  duration hysteresis with another timestamp GV. Rejected as disproportionate; the
  declaration block stays untouched.

## State model

Nine global variables, all prefixed `AC_`. Values are strings;
`fibaro.getGlobalVariable` returns strings.

### Control

| GV              | Values               | Meaning                                          |
|-----------------|----------------------|--------------------------------------------------|
| `AC_AUTOMATIC`  | `"true"` / `"false"` | **Start-gate only.** Never stops a running window. |

Parsed leniently: lowercased, and any of `true` / `1` / `yes` counts as enabled. Anything
else counts as disabled.

`AC_AUTOMATIC` must already exist. If it does not, the scene logs an error and exits without
touching the A/C. Fail-safe: an unconfigured automation must not run hardware. This is the
only variable the scene refuses to create for itself — its absence means the operator has
not opted in.

### Run state

| GV                   | Values                   | Meaning                                        |
|----------------------|--------------------------|------------------------------------------------|
| `AC_UNTIL`           | unix ts, `"0"` when idle | Deadline of the active window; also the "window is open" flag |
| `AC_STARTED_AT`      | unix ts, `"0"` when idle | When the current window opened; backs `AC_MIN_RUN_MINUTES` and the override grace period |
| `AC_COOLDOWN_UNTIL`  | unix ts, `"0"` when idle | No new start before this moment                |

These three are created automatically at first use if absent, defaulting to `"0"`, following
the `_ensureGvOnce` pattern in `FibaroLlmInsightsBridge.lua:270-277`.

### Tunables

Read fresh at every scene entry, each with a hardcoded Lua fallback:

| GV                       | Default | Meaning                                                        |
|--------------------------|---------|----------------------------------------------------------------|
| `AC_RUN_MINUTES`         | 30      | Length of the run window                                       |
| `AC_COOLDOWN_MINUTES`    | 15      | Minimum gap between a stop and the next start                  |
| `AC_MIN_RUN_MINUTES`     | 10      | Floor below which early stop is suppressed                     |
| `AC_SETPOINT`            | 22.5    | Target temperature in °C                                       |
| `AC_START_TEMP`          | 26      | Threshold for both the start decision and early stop           |

Tunables are **not** auto-created — a missing tunable silently uses its fallback, which is
the desired behavior for optional configuration. Only run-state variables, which the scene
writes, are auto-created.

`OVERRIDE_GRACE_SECONDS` (120) and `TICK_SECONDS` (60) are hardcoded Lua constants, not GVs
— they compensate for fixed properties of the QuickApp's poll timing rather than expressing
a user preference.

`AC_START_TEMP` deliberately mirrors the `value = 26` in the declaration block. The
declaration decides *when the scene runs*; this GV decides *when it stops early*. They must
be kept in agreement manually — see *Trade-offs accepted*.

With the defaults above, early stop can only fire between minute 10 and minute 30 of a
window, and the shortest possible cycle is 10 minutes running plus 15 minutes idle — a 40%
compressor duty cycle at worst, which is well within normal operating range.

## Body flow

The body dispatches on state and exits quickly in every case but one. Check order is
load-bearing.

```
1. AC_AUTOMATIC missing?        → log error, exit
2. deadline passed?             → stop A/C, arm cooldown, clear window, exit
3. window open?                 → exit (another instance owns the tick)
4. cooldown active?             → exit
5. AC_AUTOMATIC not true?       → exit
6. already running, not by us?  → arm cooldown, exit (added 2026-08-03, see below)
7. otherwise                    → START
```

**Why step 2 comes first.** It is the reboot-recovery path. A window left open by an
instance that died mid-run is cleaned up by whatever trigger arrives after the deadline. If
step 3 ran first, an orphaned window would never be closed.

**Why step 3 exists.** Sensor updates keep arriving while conditions hold, so HC3 will spawn
additional scene instances during an open window. Without this guard each would arm its own
tick timer and issue duplicate commands. The guard is in Lua rather than relying on HC3's
parallel-execution setting, so behavior does not depend on a UI toggle.

**Why `AC_AUTOMATIC` is checked at step 5, after the deadline check.** Flipping the kill
switch mid-window must not strand the A/C on permanently. The deadline stop always fires,
regardless of `AC_AUTOMATIC`; the variable only prevents *new* starts.

**Amendment (2026-08-03): step 6, already-running detection.** Originally this design
accepted "an already-running A/C is taken over" (see *Trade-offs accepted*, now removed):
if the trigger fired while the unit was already cooling — started by the remote, not this
scene — `AC_UNTIL` was still `0`, so the scene fell through to START, re-commanded the
unit, and became fully in charge of it. `AC_MIN_RUN_MINUTES`/`AC_RUN_MINUTES` then stopped
a session the user started and never asked to be timed, indistinguishable from a normal
automated cycle. In practice this reliably fired: the room being hot enough to trigger the
scene is exactly the condition under which someone would turn the A/C on by hand.

The fix applies the same principle the mid-window override check already uses — a human
driving the unit is explicit intent and wins — to the other side of the START boundary.
Step 6 resolves the mode child and checks `thermostatMode` *before* claiming a window: if
it already reads `Cool`, the scene logs it, arms `AC_COOLDOWN_UNTIL` (so a still-hot room
doesn't re-evaluate this every trigger), and returns without calling `startAc()` or writing
`AC_UNTIL`/`AC_STARTED_AT`. The unit is left entirely under manual control until the user
turns it off — there is no automation-imposed ceiling on a manually-started run. Regression
test: `fibaro/tests/autocool_harness.lua` scenario 9.

### START

```lua
fibaro.call(109, "setCoolAndSetpoint", setpoint)   -- new QuickApp method
setGv("AC_STARTED_AT", now)
setGv("AC_UNTIL", now + AC_RUN_MINUTES * 60)
-- first tick armed TICK_SECONDS out, not immediately
```

## The tick

A 60-second self-rescheduling `fibaro.setTimeout` loop living in the instance that opened
the window. It runs only while a window is open, so it costs nothing at idle: at most one
timer for 30 minutes out of every 45.

Each tick, in order:

1. **Window still ours?** If `AC_UNTIL` no longer matches the deadline this instance set,
   the window has been closed or replaced. Exit silently without rescheduling.
2. **Manual override?** If the A/C's `thermostatMode` is not `"Cool"`, someone (or another
   scene) took control. Clear run state, issue **no** stop command, arm **no** cooldown,
   exit. Suppressed for the first `OVERRIDE_GRACE_SECONDS` after start — see below.
3. **Deadline reached?** Stop, arm cooldown, clear state, exit.
4. **Early stop?** If the Tado sensor reads below `AC_START_TEMP` **and** at least
   `AC_MIN_RUN_MINUTES` have elapsed, stop, arm cooldown, clear state, exit.
5. Otherwise reschedule 60s out.

The first tick is armed `TICK_SECONDS` after START rather than run inline, so that the
`AC_UNTIL` write has settled before step 1 reads it back. An inline first tick risks reading
a stale value, standing down, and orphaning the window it just opened.

### Why the override check needs a grace period

`FibaroMideaIntegration.lua:255` writes `thermostatMode` on its temperature *child*, and
only from `_applyState` — which runs on the QuickApp's poll loop (default 30s) plus a
one-off re-poll 2s after each command (`FibaroMideaIntegration.lua:403`). Immediately after
START the child may still read `"Off"`. Without a grace period the first tick would read a
stale value and misinterpret it as the user overriding, abandoning the window instantly.
120s covers the 2s re-poll plus a missed 30s poll cycle with margin.

### Why `AC_MIN_RUN_MINUTES` exists

The start condition requires ≥26°C sustained for 600s, but early stop can fire the instant
the Tado sensor dips to 25.9°C — plausibly three minutes in, since moving a room 0.1°C is
fast. Repeated three-minute compressor runs are the standard way to wear out an air
conditioner: locked-rotor current on every start, and refrigerant pressures that never
equalize.

`AC_MIN_RUN_MINUTES` suppresses **early stop only**. The deadline stop and the
manual-override handover both ignore it — the first is the automation's contract, the second
is the user's explicit intent.

### Cooldown is measured from the stop, not the start

Every stop path writes `AC_COOLDOWN_UNTIL = os.time() + AC_COOLDOWN_MINUTES * 60` using the
actual moment of the stop. A window that ends early at minute 20 still yields a full
15-minute gap, satisfying "at least 15 minutes before it starts again".

The manual-override path is the exception: it clears state **without** arming a cooldown,
because the automation never issued a stop and has no claim on what follows.

## Child device discovery

The override check needs `thermostatMode`, which lives on the QuickApp's temperature child,
not on parent 109 (`FibaroMideaIntegration.lua:255` writes it to `temp`, while line 297
writes only `log` to the parent).

Rather than hardcode a child ID, the scene resolves it once per window:

```lua
api.get("/devices?parentId=" .. MIDEA_QA_ID)   -- pick the com.fibaro.temperatureSensor
```

If discovery fails or returns no temperature child, override detection degrades to off and
a debug line is logged. The window still runs to its deadline. Discovery failure must never
be a hard failure — losing a convenience feature is acceptable; leaving the A/C running is
not.

## QuickApp changes

Three additions to `fibaro/FibaroMideaIntegration.lua`, in the action-handler section:

```lua
function QuickApp:setCoolAndSetpoint(value)          -- what the scene calls
function QuickApp:setCoolingThermostatSetpoint(value) -- alias → setThermostatSetpoint
function QuickApp:setHeatingThermostatSetpoint(value) -- alias → setThermostatSetpoint
```

The two aliases mirror `FibaroTadoThermostatIntegration.lua:437`. They are not needed by
this scene — which uses `setCoolAndSetpoint` — but they close the bug class that made the
original scene's setpoint a no-op.

`setCoolAndSetpoint` validates with `tonumber` and warns on a bad value, matching the
existing handlers' style. It reuses `MODE_FROM_FIBARO["Cool"]` rather than a bare `2`.

## Error handling

| Case                                             | Behavior                                                   |
|--------------------------------------------------|------------------------------------------------------------|
| `AC_AUTOMATIC` missing                            | Log error, exit. Never touch the A/C.                      |
| Run-state GV missing                              | Auto-create at `"0"`, continue.                            |
| Tunable GV missing or unparseable                 | Use the Lua fallback, continue.                            |
| `fibaro.setGlobalVariable` throws                 | `pcall`-wrapped, logged, continue. See below.              |
| Child discovery fails                             | Override detection off; window still honors its deadline.  |
| `fibaro.getValue` on the Tado sensor returns nil  | Skip the early-stop check this tick; deadline still enforced. |
| Bridge unreachable                                | `_sendCommand` logs the failure. The scene does not retry. |

GV writes are wrapped in a closure inside `pcall`, per the comment at
`FibaroLlmInsightsBridge.lua:288-290`: calling `fibaro.setGlobalVariable` directly through
`pcall(fn, a, b)` confuses the HC3 SDK argument parser on some firmwares.

The scene does not verify that a stop command succeeded. If the bridge is unreachable at the
deadline, the A/C keeps running and state is cleared anyway. Retrying would require the
scene to stay alive indefinitely on a failure it cannot resolve; the `ac_stopped` fact
simply never appears, which is visible in the database.

## Trade-offs accepted

- **Reboot mid-window with an already-cooled room strands the A/C.** If HC3 restarts during
  a window and the room has dropped below 26°C, no trigger can fire (conditions are false)
  and no timer survives, so the A/C holds its setpoint until the room warms back up or
  someone intervenes. Closing this would require moving the thresholds into Lua and
  reworking the declaration block. Accepted deliberately.
- **`AC_START_TEMP` duplicates the `26` in the declaration.** Changing one without the other
  yields a scene that starts and stops on different thresholds. Documented in the scene
  header.
- **Early-stop reads one sensor.** Only the Tado (127) is checked, not the WS90 apparent
  temperature (147), which is an outdoor-influenced reading and would rarely drop first.
- **Stop precision is ±60s**, bounded by the tick interval.
- **GV churn.** Each duty cycle writes ~6 GV updates, each producing an MQTT message and a
  `global_variables` upsert. Negligible at ~1–2 cycles/hour, and it doubles as an audit log.
- **Manual override is detected by mode alone.** Changing the setpoint by hand while leaving
  the mode on `Cool` does not count as taking over; the deadline stop still fires.

## Testing

HC3 scenes have no automated test harness in this repo, matching `FibaroSmokeAlert.lua`.
Verification is manual, against the `facts` and `global_variables` tables the platform
already populates.

Scenario checklist:

1. Normal cycle — starts, `ac_started` fact appears, stops ~30 min later with `ac_stopped`,
   `AC_COOLDOWN_UNTIL` set ~15 min out.
2. Cooldown respected — conditions still true after the stop; no restart before the cooldown
   expires.
3. `AC_AUTOMATIC = false` at rest — conditions true, nothing starts.
4. `AC_AUTOMATIC = false` mid-window — the window still completes and stops on schedule.
5. Early stop — force the Tado sensor below 26°C after `AC_MIN_RUN_MINUTES`; A/C stops and
   cooldown is armed from that moment.
6. Short-cycle guard — force the sensor below 26°C within `AC_MIN_RUN_MINUTES`; the A/C
   keeps running.
7. Manual override — switch the A/C to Fan mid-window; the scene abandons the window, issues
   no stop, and arms no cooldown.
8. Concurrent instances — confirm repeated triggers during a window produce exactly one
   `ac_started` fact.
9. Reboot recovery — restart HC3 mid-window with the room still ≥26°C; the next trigger
   issues the overdue stop.
10. Setpoint actually applied — confirm `target_temp` in the `ac_started` fact metadata
    equals `AC_SETPOINT`, not the unit's previous value. This is the regression test for the
    original `setCoolingThermostatSetpoint` bug.
11. Manual start before trigger — turn the A/C on by hand while the room is hot; once the
    scene's trigger fires, confirm it does not re-command the unit, does not open a window,
    and never stops it. This is the regression test for the 2026-08-03 fix (see the
    step 6 amendment above).

Scenarios 1, 5, 7, 10 and 11 are the ones that would silently pass with broken logic, so
they matter most.
