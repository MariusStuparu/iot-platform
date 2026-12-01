# A/C Door-Open Safety Override — Design

**Date:** 2026-08-05
**Status:** Approved, implemented

## Goal

Extend `FibaroAutoCooling.lua` (scene 141) so that opening the living room door (device 197,
"DOOR living", `com.fibaro.binarySensor`) instantly turns the A/C off, regardless of whether
this scene or a human started it. When the door closes again, the scene resumes normal
monitoring — it does not force a start, even if the room is already hot enough to otherwise
qualify.

## Background

### The existing "manual control is sacred" philosophy does not apply here

`FibaroAutoCooling.lua` currently goes out of its way to leave a manually-started A/C session
alone (step 6's "already running, not by us" guard, and the tick loop's mid-window override
check — see `2026-07-31-auto-cooling-scene-design.md`). The door override is explicitly the
opposite: an open door means the unit is cooling the outside no matter who turned it on, so
this check must win over manual control, not defer to it.

### The scene's own bookkeeping can drift from the physical unit

Investigated directly on 2026-08-05: the scene's global variables (`AC_UNTIL`,
`AC_STARTED_AT`) can describe an "open window" while the Midea Bridge reports the unit's
actual `power` as `false` — a command issued by `startAc()` had no confirmed effect, and
nothing in the scene detects that. Deciding "is the A/C actually running" for this feature
therefore has to use the same live check the tick loop already uses for override detection —
`findAcModeDevice()` + `acMode()` reading the QuickApp child's real `thermostatMode` — not
`AC_UNTIL`.

### `sourceTrigger` is an established pattern, not a new dependency

`FibaroSmokeAlert.lua` already relies on the HC3 Lua scene global `sourceTrigger`
(`sourceTrigger.type`, `sourceTrigger.deviceID`) to know which condition caused a given
execution. This feature reuses that exact idiom to distinguish "this execution happened
because the door just changed" from "this execution happened for some unrelated reason while
the door is currently closed" — the distinction that makes "resume monitoring, don't force a
start" possible without inventing new state.

### No new persisted state is needed

Every other run-state value this scene tracks (`AC_UNTIL`, `AC_STARTED_AT`,
`AC_COOLDOWN_UNTIL`) exists because a pending Lua timer dies with a killed scene instance.
The door's open/closed state has no equivalent problem — it is always available fresh from
`fibaro.getValue(197, "value")`, and HC3 already persists it. Adding a mirror GV would just be
another thing that can drift.

## Approach

A single new gate at the very top of the existing body, evaluated before any of the current
steps (overdue-window recovery, window-open adoption, cooldown, kill switch, already-running
check, START). Two outcomes:

1. **Door is open right now** (regardless of what triggered this execution): if the unit
   appears to be running by *either* signal — `acMode() == "Cool"` (live child state) *or*
   `AC_UNTIL` shows an open window (`gvNumber("AC_UNTIL") > 0`) — call the existing
   `finishWindow("door open")` — stops it, arms `AC_COOLDOWN_MINUTES` from this moment, clears
   window state — then exit. Only when *both* signals say idle is this a no-op (no command, no
   cooldown), so idly opening a door while the A/C is already off does not push out an
   unrelated cooldown.
   Checking either signal, not `acMode()` alone, matters because `acMode()` reads the
   QuickApp child's `thermostatMode`, which lags a real power-on by up to the QuickApp's poll
   cycle (the same lag `OVERRIDE_GRACE_SECONDS` exists to cover elsewhere in this file). A door
   opened in the few seconds right after a scene-initiated start — plausibly the likeliest
   moment, since starting the unit and someone walking through a door are both keyed to "the
   room got hot" — would read stale/`Off` and be missed by `acMode()` alone. `AC_UNTIL` catches
   that case immediately, since the scene itself just wrote it.
2. **Door is closed, and `sourceTrigger` shows this execution was caused by the door device
   itself**: exit immediately, before any of the existing start-decision logic runs. A
   coincidental temperature-triggered execution that happens to run while the door is already
   closed is *not* affected by this branch — only the door-close event itself is inert.

Everything below this gate — overdue recovery, cooldown, kill switch, manual-override
detection, START, and the tick loop — is unchanged.

### Considered and rejected

- **Tick-loop-only polling** (check the door inside the existing 60s `tick()` instead of
  adding a trigger). Rejected: too slow for "instantly," and blind exactly when it matters —
  the tick loop only runs while this scene has an open window (`AC_UNTIL` set), so it would
  never notice the door during a manually-started session, which must also be covered per the
  Goal.
- **A second, separate "door watcher" scene.** Rejected on the same grounds the original
  design doc already rejected a two-scene split: it would duplicate access to
  `AC_COOLDOWN_MINUTES`/`finishWindow`-equivalent logic or require cross-scene state
  coordination through the same GVs anyway, for no benefit over one gate in the existing body.
- **A new `AC_DOOR_OPEN`-style GV** to remember door state or a "paused" flag. Rejected: the
  door's own HC3 property is already the persisted, observable state; a mirror GV would only
  add a second thing that can go stale relative to the first.

## Trigger declaration change

Scene 141's condition tree changes from a single `all` group to a top-level `any` of two
branches:

```
any:
  all:                                          -- unchanged
    - device 33, value >= 26, duration 600s, isTrigger: true
    - global-variable AC_AUTOMATIC == "true", isTrigger: true
  device 197, property "value", any change, isTrigger: true    -- NEW
```

No value or duration constraint on the door branch — HC3's "any change" trigger type is
enough; the Lua body reads the live value itself.

## Body flow

```lua
local DOOR_SENSOR_ID = 197   -- "DOOR living" binary sensor, com.fibaro.binarySensor
```

A new helper alongside `tadoTemp()` in the DEVICE ACCESS section, following the same
pcall-and-fail-safe pattern:

```lua
local function doorIsOpen()
    local ok, value = pcall(fibaro.getValue, DOOR_SENSOR_ID, "value")
    if not ok then return false end
    return value == true
end
```

Inserted immediately after the `AC_AUTOMATIC` existence check (current step 1), before every
other step:

```lua
if doorIsOpen() then
    local modeDeviceId = findAcModeDevice()
    if (modeDeviceId and acMode(modeDeviceId) == "Cool") or gvNumber("AC_UNTIL") > 0 then
        finishWindow("door open")
    end
    return
end

if sourceTrigger and sourceTrigger.type == "device" and sourceTrigger.deviceID == DOOR_SENSOR_ID then
    log("Door closed — resuming monitoring, not forcing a start")
    return
end
```

`finishWindow()` is safe to call even when `AC_UNTIL` is already `0` (idle) — it always calls
`stopAc()`, arms the cooldown, and clears state, none of which requires a window to have been
open. The `or gvNumber("AC_UNTIL") > 0` arm exists specifically to catch a session this scene
itself just started, before `acMode()` has caught up to `"Cool"`.

Note: in the actual code these two blocks are NOT adjacent. The door-open block (step 2 below)
stays at the top, immediately after the `AC_AUTOMATIC` existence check. The door-closed block
(step 5 below) sits lower, after overdue-window recovery and window adoption — see "Updated step
order" and the rationale paragraph immediately following it for why.

Updated step order (revised after the final review found the original ordering could orphan
an open window — see below):

```
1. AC_AUTOMATIC missing?                 → log error, exit
2. door open?                            → stop if acMode=='Cool' OR AC_UNTIL open, exit
3. overdue window?                      → stop, arm cooldown, clear window, exit
4. window open?                         → adopt tick, exit
5. door just closed (sourceTrigger)?     → exit, no start decision this entry
6. cooldown active?                     → exit
7. AC_AUTOMATIC not true?               → exit
8. already running, not by us?          → arm cooldown, exit
9. otherwise                            → START
```

The door-closed check (step 5) sits after overdue-recovery and window-adoption, not
immediately after the door-open check, because scene 141 has `restart: true`: a door-close
trigger's arrival always kills the previous instance and its pending tick. If the door-closed
branch returned before adoption ran, a door-close arriving while a window was genuinely still
open would orphan it — nothing left to stop the A/C at its deadline. Running overdue-recovery
and adoption first, then letting the door-closed branch only suppress the START decision
further down, keeps both guarantees: the window is never orphaned, and a door-close still never
forces an immediate start.

No changes to `ensureStateGvs`, `STATE_GVS`, tunables, the tick loop, `startAc`, or `stopAc`.

## Error handling

| Case | Behavior |
|---|---|
| `fibaro.getValue(197, "value")` throws or returns non-boolean | `pcall`-wrapped like `tadoTemp()`; treated as `doorOpen = false` (fail toward "don't block a start," matching the file's existing bias toward not stranding the automation over a sensor read failure) |
| `findAcModeDevice()` finds no child while door is open, and `AC_UNTIL` is also `0` | Skip the stop (no signal says it's running); still exit before any start logic. Mirrors the existing override-detection degradation. |
| `sourceTrigger` is `nil` (e.g. manual scene run from HC3 UI) | Treated as "not a door-close event" — falls through to the existing flow, same as any other non-door trigger |
| Door already closed at scene install time, `AC_UNTIL` open from before this feature existed | No special migration needed — the new gate simply evaluates false and the existing flow proceeds unchanged |

## Testing

`fibaro/tests/autocool_harness.lua` currently has no `sourceTrigger` stub — the harness's `env`
must gain one (default `nil`, settable per scenario) and the door device must be added to the
world's `devices` table. New scenarios:

1. Door opens immediately after a scene-initiated start, before the mode child has caught up
   to `"Cool"` (`acMode()` alone would read stale/nil) → A/C still stops, via the `AC_UNTIL`
   arm of the check. This is the regression test for the just-started race this design was
   revised to close.
2. Door opens mid-window once the mode child has caught up → A/C stops, cooldown armed, window
   cleared.
3. Door opens while the unit is running manually (no window open, `acMode() == "Cool"` is the
   only true signal) → A/C stops, cooldown armed anyway (regression test for the "override
   manual control" requirement).
4. Door opens while the A/C is already off (both signals false) → no command sent,
   `AC_COOLDOWN_UNTIL` unchanged (regression test for the "no cooldown push-out from an idle
   door" behavior).
5. Door is open and a coincidental temperature-triggered execution fires → no start, same as
   any entry while the door gate is active.
6. Door closes (`sourceTrigger` set to the door device) with start conditions otherwise already
   satisfied → no start on this entry.
7. Door closes, then a later, independent temperature trigger fires (different `sourceTrigger`)
   with conditions still satisfied → starts normally, unaffected by the earlier door-close.

Scenarios 1, 3, and 6 are the ones that would silently pass with a naive implementation
(checking `acMode()` alone and missing the just-started race; checking `AC_UNTIL` alone and
missing a manually-started session; or not gating on `sourceTrigger` and letting door-close
fall through to START) — they matter most.
