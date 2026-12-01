# A/C Door-Open Safety Override Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Opening device 197 ("DOOR living") instantly stops the Midea A/C regardless of who
started it; closing the door only resumes monitoring, never forces a start.

**Architecture:** One new gate at the top of `FibaroAutoCooling.lua`'s existing scene body,
evaluated before every other step. Reuses `finishWindow()`, `findAcModeDevice()`, and `acMode()`
unchanged; adds one constant, one helper function, and ~12 lines in the body. No new global
variables — the door's own HC3 property is the only state this needs, and `sourceTrigger`
(already used by `FibaroSmokeAlert.lua`) distinguishes a door-close execution from a
coincidental one.

**Tech Stack:** HC3 Lua (5.3 on the hub, 5.5 in the local test harness), the offline harness in
`fibaro/tests/autocool_harness.lua` (`just test-lua` / `lua fibaro/tests/autocool_harness.lua`).
No Python/k8s changes — this is entirely within `fibaro/`.

## Global Constraints

- Spec: `docs/superpowers/specs/2026-08-05-door-override-design.md` — read it before starting;
  every requirement below traces back to it.
- The door-open check must trigger a stop on **either** `acMode(modeDeviceId) == "Cool"` **or**
  `gvNumber("AC_UNTIL") > 0` — not `acMode()` alone. (Revised from the original spec draft
  during planning; see the spec's Approach section for why `acMode()` alone misses a
  just-started session.)
- No new HC3 global variables. The door's live value and `sourceTrigger` are the only inputs.
- HC3 scenes have no automated deploy path from this repo — the actual trigger-declaration
  change and script paste happen by hand in the HC3 web UI (see "Manual deployment" at the end
  of this plan). Nothing in the task list touches the live hub.
- Per this user's global instructions, git operations (`git add`/`commit`/etc.) are never run
  by the assistant — the commit steps below are written for whoever executes this plan by hand,
  or need explicit user confirmation before an agent runs them.

---

## Task 1: Door-open gate in FibaroAutoCooling.lua

**Files:**
- Modify: `fibaro/tests/autocool_harness.lua`
- Modify: `fibaro/FibaroAutoCooling.lua`
- Modify: `fibaro/tests/README.md`
- Modify: `docs/superpowers/specs/2026-08-05-door-override-design.md:3` (status line only)

**Interfaces:**
- Consumes (already exist in `FibaroAutoCooling.lua`): `finishWindow(reason)`,
  `findAcModeDevice()` (returns device id or `nil`), `acMode(deviceId)` (returns a string in
  `KNOWN_MODES` or `nil`), `gvNumber(name)` (returns a number, `0` if absent/unparseable), `log(msg)`.
- Produces: `DOOR_SENSOR_ID` (local constant, `197`), `doorIsOpen()` (local function, no args,
  returns boolean). Nothing outside this file consumes these.
- Harness produces: `w.env.sourceTrigger` (settable directly by test code between `w.run()`
  calls, e.g. `w.env.sourceTrigger = {type = "device", deviceID = 197}`), and `w.devices[197]`
  (a stub door device, `{value = false}` by default via `liveSetup()`).

- [ ] **Step 1: Add `sourceTrigger` support and a stub door device to the harness**

In `fibaro/tests/autocool_harness.lua`, find the `w.env` table inside `newWorld`:

```lua
  w.env = {
    fibaro = fibaro, api = api,
    os = {time = function() return math.floor(w.clock) end, date = os.date},
    math = math, string = string, table = table, tostring = tostring,
    tonumber = tonumber, type = type, pcall = pcall, ipairs = ipairs,
    pairs = pairs, print = print, error = error, select = select,
  }
```

Replace with:

```lua
  w.env = {
    fibaro = fibaro, api = api,
    os = {time = function() return math.floor(w.clock) end, date = os.date},
    math = math, string = string, table = table, tostring = tostring,
    tonumber = tonumber, type = type, pcall = pcall, ipairs = ipairs,
    pairs = pairs, print = print, error = error, select = select,
    sourceTrigger = opts.source_trigger,   -- mutate directly (w.env.sourceTrigger = {...})
                                            -- between w.run() calls to simulate which
                                            -- condition caused a given trigger
  }
```

Then find `liveSetup`:

```lua
local function liveSetup(extra)
  local o = {
    gvs = {
      AC_AUTOMATIC = "true", AC_RUN_MINUTES = "30", AC_COOLDOWN_MINUTES = "15",
      AC_MIN_RUN_MINUTES = "10", AC_SETPOINT = "22", AC_START_TEMP = "26",
    },
    devices  = {[33] = {value = 27.0}, [110] = {}},  -- 33 is TADO_SENSOR_ID; 110 has NO thermostatMode
    children = {{id = 110, type = "com.fibaro.temperatureSensor"}},
  }
  for k, v in pairs(extra or {}) do o[k] = v end
  return o
end
```

Replace with:

```lua
local function liveSetup(extra)
  local o = {
    gvs = {
      AC_AUTOMATIC = "true", AC_RUN_MINUTES = "30", AC_COOLDOWN_MINUTES = "15",
      AC_MIN_RUN_MINUTES = "10", AC_SETPOINT = "22", AC_START_TEMP = "26",
    },
    -- 33 is TADO_SENSOR_ID; 110 has NO thermostatMode; 197 is DOOR_SENSOR_ID, closed by default
    devices  = {[33] = {value = 27.0}, [110] = {}, [197] = {value = false}},
    children = {{id = 110, type = "com.fibaro.temperatureSensor"}},
  }
  for k, v in pairs(extra or {}) do o[k] = v end
  return o
end
```

- [ ] **Step 2: Append 7 new scenarios to the harness**

In `fibaro/tests/autocool_harness.lua`, find the end of scenario 9 and the final summary:

```lua
  w.advance(21 * 60)   -- past the old AC_MIN_RUN_MINUTES floor
  check("never stopped", #w.methodCalls("setThermostatMode") == 0)
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
```

Insert the new scenarios between scenario 9's closing `end` and the final `print`/`os.exit`:

```lua
  w.advance(21 * 60)   -- past the old AC_MIN_RUN_MINUTES floor
  check("never stopped", #w.methodCalls("setThermostatMode") == 0)
end

print("\n== 10. Door opens immediately after a scene-initiated start (mode not yet caught up): still stops ==")
do
  local w = newWorld(liveSetup())
  w.run()                                   -- starts the A/C; device 110 has NO thermostatMode yet
  check("A/C started", #w.methodCalls("setCoolAndSetpoint") == 1)

  w.devices[197].value = true
  w.env.sourceTrigger = {type = "device", deviceID = 197}
  w.run()

  local stops = w.methodCalls("setThermostatMode")
  check("A/C stopped even though acMode() has not caught up to Cool yet",
        #stops == 1 and stops[1].args[1] == "Off")
  check("cooldown armed", tonumber(w.gvs.AC_COOLDOWN_UNTIL or "0") > 0)
  check("window cleared", tonumber(w.gvs.AC_UNTIL or "-1") == 0)
end

print("\n== 11. Door opens mid-window once the mode child has caught up: stop + cooldown, window cleared ==")
do
  local w = newWorld(liveSetup())
  w.run()
  check("A/C started", #w.methodCalls("setCoolAndSetpoint") == 1)

  w.advance(5 * 60)
  w.devices[110].thermostatMode = "Cool"    -- QuickApp's poll has caught up by now
  w.devices[197].value = true
  w.env.sourceTrigger = {type = "device", deviceID = 197}
  w.run()

  local stops = w.methodCalls("setThermostatMode")
  check("A/C stopped", #stops == 1 and stops[1].args[1] == "Off")
  check("cooldown armed", tonumber(w.gvs.AC_COOLDOWN_UNTIL or "0") > 0)
  check("window cleared", tonumber(w.gvs.AC_UNTIL or "-1") == 0)
end

print("\n== 12. Door opens while the A/C is running manually (no window open): stop + cooldown anyway ==")
do
  local w = newWorld(liveSetup())
  w.devices[110].thermostatMode = "Cool"   -- started by hand, no window ever opened
  w.devices[197].value = true
  w.env.sourceTrigger = {type = "device", deviceID = 197}
  w.run()

  local stops = w.methodCalls("setThermostatMode")
  check("A/C stopped even though this scene never started it",
        #stops == 1 and stops[1].args[1] == "Off")
  check("cooldown armed", tonumber(w.gvs.AC_COOLDOWN_UNTIL or "0") > 0)
end

print("\n== 13. Door opens while the A/C is already off: no command, no cooldown push-out ==")
do
  local w = newWorld(liveSetup())
  w.devices[197].value = true
  w.env.sourceTrigger = {type = "device", deviceID = 197}
  w.run()

  check("no command sent", #w.methodCalls("setThermostatMode") == 0
        and #w.methodCalls("setCoolAndSetpoint") == 0)
  check("no cooldown armed", tonumber(w.gvs.AC_COOLDOWN_UNTIL or "0") == 0)
end

print("\n== 14. Door open blocks a would-be start on a coincidental (non-door) trigger ==")
do
  local w = newWorld(liveSetup())
  w.devices[197].value = true
  w.env.sourceTrigger = {type = "device", deviceID = 33}   -- a normal temperature trigger, NOT the door
  w.run()

  check("no start while the door is open", #w.methodCalls("setCoolAndSetpoint") == 0)
end

print("\n== 15. Door closes with start conditions already satisfied: no start forced by that entry ==")
do
  local w = newWorld(liveSetup())
  w.env.sourceTrigger = {type = "device", deviceID = 197}   -- this entry IS the door closing
  w.run()

  check("no start forced by the door-close event itself",
        #w.methodCalls("setCoolAndSetpoint") == 0)
end

print("\n== 16. Door closes, then a later independent temperature trigger starts normally ==")
do
  local w = newWorld(liveSetup())
  w.env.sourceTrigger = {type = "device", deviceID = 197}
  w.run()
  check("no start on the door-close entry", #w.methodCalls("setCoolAndSetpoint") == 0)

  w.advance(60)
  w.env.sourceTrigger = {type = "device", deviceID = 33}
  w.run()
  check("starts normally on the next temperature trigger",
        #w.methodCalls("setCoolAndSetpoint") == 1)
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
```

- [ ] **Step 3: Run the harness and confirm the new scenarios fail**

Run: `lua fibaro/tests/autocool_harness.lua`

Expected: scenarios 1-9 still `PASS` (unchanged). Scenarios 10-16 `FAIL` — the scene doesn't
reference device 197 or `sourceTrigger` yet, so opening/closing the stub door has no effect at
all on its behavior. Confirms the new tests actually exercise something.

- [ ] **Step 4: Add the `DOOR_SENSOR_ID` constant**

In `fibaro/FibaroAutoCooling.lua`, find:

```lua
-- Drives the early-stop check (tadoTemp()). Switched from 127 (Tado thermostat
-- temperature, sits in the supply airflow) to 33 ("TEMP living") on 2026-08-03:
-- 127 read 0.6-1.5C low while the A/C ran, so AC_START_TEMP tripped early and
-- every run bottomed out at AC_MIN_RUN_MINUTES instead of the intended window.
-- See docs/superpowers/specs/2026-07-31-auto-cooling-scene-design.md amendment.
local TADO_SENSOR_ID = 33
```

Add immediately after it:

```lua

-- Drives the door-open override (see the DOOR OVERRIDE header note and
-- docs/superpowers/specs/2026-08-05-door-override-design.md). No tunable
-- fallback like the AC_* GVs — this is wiring, not a user preference.
local DOOR_SENSOR_ID = 197   -- "DOOR living" binary sensor
```

- [ ] **Step 5: Add the `doorIsOpen()` helper**

In `fibaro/FibaroAutoCooling.lua`, find `tadoTemp()`:

```lua
local function tadoTemp()
    local ok, value = pcall(fibaro.getValue, TADO_SENSOR_ID, "value")
    if not ok then return nil end
    return tonumber(value)
end
```

Add immediately after it:

```lua

-- Fails toward "closed" (false) on a read error, matching this file's existing
-- bias toward not stranding the automation over a sensor read failure — see
-- tadoTemp() above and its callers.
local function doorIsOpen()
    local ok, value = pcall(fibaro.getValue, DOOR_SENSOR_ID, "value")
    if not ok then return false end
    return value == true
end
```

- [ ] **Step 6: Insert the door gate into the scene body**

In `fibaro/FibaroAutoCooling.lua`, find:

```lua
local enabled = isEnabled()
if enabled == nil then
    warn("Global variable AC_AUTOMATIC does not exist — refusing to control the A/C. "
        .. "Create it under Settings → Variables with value \"true\" or \"false\".")
    return
end

local now      = os.time()
local deadline = gvNumber("AC_UNTIL")
```

Replace with:

```lua
local enabled = isEnabled()
if enabled == nil then
    warn("Global variable AC_AUTOMATIC does not exist — refusing to control the A/C. "
        .. "Create it under Settings → Variables with value \"true\" or \"false\".")
    return
end

-- Door override: wins over everything below, including a manually-started
-- session (see the DOOR OVERRIDE header note). Either signal — a live "Cool"
-- reading or an open window — is enough to attempt the stop; acMode() alone
-- would miss a session this scene just started, since the QuickApp child's
-- thermostatMode lags a real power-on by up to its poll cycle (the same lag
-- OVERRIDE_GRACE_SECONDS exists to cover below). Only when both say idle is
-- this a no-op, so an idle door does not push out an unrelated cooldown.
if doorIsOpen() then
    local modeDeviceId = findAcModeDevice()
    if (modeDeviceId and acMode(modeDeviceId) == "Cool") or gvNumber("AC_UNTIL") > 0 then
        finishWindow("door open")
    end
    return
end

-- Door just closed: resume monitoring only. sourceTrigger (same idiom as
-- FibaroSmokeAlert.lua) is what lets this execution — specifically caused by
-- the door changing — exit without making a start decision, while a
-- coincidental temperature-triggered execution that happens to run while the
-- door is already closed is NOT suppressed by this branch.
if sourceTrigger and sourceTrigger.type == "device" and sourceTrigger.deviceID == DOOR_SENSOR_ID then
    log("Door closed — resuming monitoring, not forcing a start")
    return
end

local now      = os.time()
local deadline = gvNumber("AC_UNTIL")
```

- [ ] **Step 7: Update the header comment block**

In `fibaro/FibaroAutoCooling.lua`, find:

```lua
    Design doc: docs/superpowers/specs/2026-07-31-auto-cooling-scene-design.md
```

Replace with:

```lua
    Design doc: docs/superpowers/specs/2026-07-31-auto-cooling-scene-design.md
    Door override doc: docs/superpowers/specs/2026-08-05-door-override-design.md
```

Then find the `SETUP IN HC3` section:

```lua
    ── SETUP IN HC3 ────────────────────────────────────────────
      1. Create a new scene → choose "Lua" type.
      2. In the Trigger section, add (operator: all):
           Device 127 (Tado temperature)      value >= 26  for 600s
           Device 147 (WS90 apparent temp)    value >= 26
      3. Paste this script into the Lua editor.
      4. Create the global variable AC_AUTOMATIC (Settings → Variables) with
         value "true" or "false". The scene refuses to run without it — see
         isEnabled() below. Tunables fall back to DEFAULTS when absent, and the
         three run-state variables are created on first trigger; if that creation
         fails the scene logs a warning and will not start the A/C at all.
      5. Requires FibaroMideaIntegration to expose setCoolAndSetpoint().

    Regression tests: fibaro/tests/autocool_harness.lua (`just test-lua`).

    ── KEEP IN SYNC ────────────────────────────────────────────
```

Replace with (this also corrects a pre-existing drift in step 2 — the deployed scene's actual
condition is device 33 + `AC_AUTOMATIC`, not devices 127/147; confirmed directly against the
live scene on 2026-08-05):

```lua
    ── SETUP IN HC3 ────────────────────────────────────────────
      1. Create a new scene → choose "Lua" type.
      2. In the Trigger section, use operator "any" over two branches:
           all:
             Device 33 (TEMP living)    value >= 26  for 600s
             Global variable AC_AUTOMATIC == "true"
           Device 197 (DOOR living)     value — any change
         The door branch has no value/duration constraint; the Lua body reads
         it live. See docs/superpowers/specs/2026-08-05-door-override-design.md.
      3. Paste this script into the Lua editor.
      4. Create the global variable AC_AUTOMATIC (Settings → Variables) with
         value "true" or "false". The scene refuses to run without it — see
         isEnabled() below. Tunables fall back to DEFAULTS when absent, and the
         three run-state variables are created on first trigger; if that creation
         fails the scene logs a warning and will not start the A/C at all.
      5. Requires FibaroMideaIntegration to expose setCoolAndSetpoint().

    Regression tests: fibaro/tests/autocool_harness.lua (`just test-lua`).

    ── DOOR OVERRIDE ────────────────────────────────────────────
    Opening device 197 (DOOR living) turns the A/C off instantly, regardless of
    who started it — this overrides the "manual control is sacred" rule that
    governs the rest of the file. Closing the door only resumes monitoring; it
    never forces a start (distinguished via sourceTrigger, the same idiom
    FibaroSmokeAlert.lua uses). See the design doc above for the full rationale,
    including why this needs no new global variable.

    ── KEEP IN SYNC ────────────────────────────────────────────
```

- [ ] **Step 8: Run the harness and confirm everything passes**

Run: `lua fibaro/tests/autocool_harness.lua` (or `just test-lua`)

Expected: `16 passed, 0 failed` (scenarios 1-9 unchanged, 10-16 now green).

- [ ] **Step 9: Update the harness README**

In `fibaro/tests/README.md`, find:

```markdown
## autocool_harness.lua

Covers `FibaroAutoCooling.lua`: window start, deadline stop, early stop under the
minimum-run floor, manual-override release, cooldown, overdue-window recovery,
and survival of a killed scene instance.
```

Replace with:

```markdown
## autocool_harness.lua

Covers `FibaroAutoCooling.lua`: window start, deadline stop, early stop under the
minimum-run floor, manual-override release, cooldown, overdue-window recovery,
survival of a killed scene instance, and the door-open safety override (stopping
a session regardless of who started it, including the race window right after a
scene-initiated start before the QuickApp's mode child has caught up, and
resuming monitoring without forcing a start when the door closes). The door
scenarios are the regression tests for
`docs/superpowers/specs/2026-08-05-door-override-design.md`.
```

- [ ] **Step 10: Update the design doc status**

In `docs/superpowers/specs/2026-08-05-door-override-design.md`, find:

```markdown
**Status:** Approved, not yet implemented
```

Replace with:

```markdown
**Status:** Approved, implemented
```

- [ ] **Step 11: Commit**

```bash
git add fibaro/FibaroAutoCooling.lua fibaro/tests/autocool_harness.lua fibaro/tests/README.md docs/superpowers/specs/2026-08-05-door-override-design.md
git commit -m "$(cat <<'EOF'
Add door-open safety override to FibaroAutoCooling

Opening device 197 (DOOR living) instantly stops the A/C regardless of
who started it; closing the door only resumes monitoring, never forces
a start. See docs/superpowers/specs/2026-08-05-door-override-design.md.
EOF
)"
```

(Per this user's global instructions, the assistant does not run git commands itself — this
step is for whoever executes the plan, or needs explicit confirmation first.)

---

## Manual deployment (outside this repo, not a checkbox task)

HC3 scenes are pasted into the web UI by hand — this account's HC3 REST credentials are
read-only for writes (`POST` calls 403), so nothing here can be scripted from the cluster.
After Task 1 is committed:

1. Open scene 141 ("A/C automation") in the HC3 web UI.
2. Change the trigger declaration to the `any` / nested `all` / door-branch structure described
   in the updated `SETUP IN HC3` header comment (Step 7 above) and in the spec's "Trigger
   declaration change" section.
3. Replace the scene's Lua body with the updated `fibaro/FibaroAutoCooling.lua`.
4. Save. No new global variable needs to be created — `AC_AUTOMATIC` and the three run-state
   GVs are unchanged.
5. Verify, via the Debug Messages panel (filter by `FIBAROAUTOCOOLING` — see
   `reference_hc3_rest_from_cluster.md` on why a case-sensitive or
   `sourceId`-filtered search will falsely show nothing):
   a. Start the A/C **by hand** (not via the scene) and open the door — confirm
      a "Stopped A/C (door open)" line appears. This is the actual new
      guarantee (overriding manual control), not just a scene-started session.
   b. Close the door and confirm a "Door closed — resuming monitoring, not
      forcing a start" line appears. This is the only field evidence that
      `sourceTrigger.deviceID` is the correct field name on this firmware —
      if it's wrong, a door close silently falls through into the normal
      start decision instead of being suppressed.
   c. After saving, `GET` scene 141's condition tree over the read-only HC3
      REST path (see `reference_hc3_rest_from_cluster.md`) and paste the
      result into the design doc's "Trigger declaration change" section, so
      the next drift between documented and actual trigger config is
      detectable instead of being found a year later.
