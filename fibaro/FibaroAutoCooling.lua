--[[
    FibaroAutoCooling — HC3 Lua Scene
    Duty-cycles the Midea A/C: start it when the room has been hot for a while,
    run for a bounded window, stop, then refuse to restart until a cooldown has
    elapsed. Gated by the AC_AUTOMATIC global variable.

    Design doc: docs/superpowers/specs/2026-07-31-auto-cooling-scene-design.md
    Door override doc: docs/superpowers/specs/2026-08-05-door-override-design.md

    ── HOW STATE SURVIVES ──────────────────────────────────────
    Authoritative state lives in HC3 global variables, never in this instance.
    A pending timer dies with its scene instance, and this scene has "restart"
    enabled in HC3, so that happens on every re-trigger — not just on an HC3
    restart or a scene edit. Instances are therefore treated as disposable: each
    trigger either opens a window or adopts the one already in AC_UNTIL and arms
    its own tick, and an expired window is stopped by whatever instance finds it.

    That makes the three run-state variables load-bearing rather than incidental.
    If they do not exist, HC3 accepts writes to them silently and hands back ""
    on read, so the scene would start the A/C and then lose every trace of the
    window — which is exactly the failure this design guards against. Hence
    gvExists(), the read-back before starting, and the refusal to start at all
    when AC_UNTIL cannot be persisted.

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
    never forces a start (distinguished via sourceTrigger, the same
    device-vs-other-trigger idiom used elsewhere in this scene). See the design doc above for the full rationale,
    including why this needs no new global variable. IMPORTANT: the door branch
    in the trigger declaration must NOT be nested inside the AC_AUTOMATIC "all"
    group — it needs its own top-level "any" branch (see SETUP IN HC3 above), or
    this override silently stops firing whenever automation is off, which is
    exactly when a human is most likely to be running the A/C by hand.

    ── KEEP IN SYNC ────────────────────────────────────────────
    The 26 in the trigger conditions and AC_START_TEMP below are the same
    threshold expressed twice: HC3 decides when this scene *runs*, AC_START_TEMP
    decides when it stops early. Changing one without the other produces a scene
    that starts and stops on different temperatures.
--]]

--[[
Example trigger config::

{
  conditions = { {
      id = 197,
      isTrigger = true,
      operator = "==",
      property = "value",
      type = "device",
      value = true
    }, {
      id = 197,
      isTrigger = true,
      operator = "==",
      property = "value",
      type = "device",
      value = false
    }, {
      conditions = { {
          id = 33,
          isTrigger = true,
          operator = ">=",
          property = "value",
          type = "device",
          value = 26
        }, {
          isTrigger = true,
          operator = "==",
          property = "AC_AUTOMATIC",
          type = "global-variable",
          value = "true"
        } },
      operator = "all"
    } },
  operator = "any"
}
--]]

-- ============================================================
-- CONFIGURATION
-- ============================================================

local MIDEA_QA_ID    = 109   -- FibaroMideaIntegration QuickApp parent
-- Drives the early-stop check (tadoTemp()). Switched from 127 (Tado thermostat
-- temperature, sits in the supply airflow) to 33 ("TEMP living") on 2026-08-03:
-- 127 read 0.6-1.5C low while the A/C ran, so AC_START_TEMP tripped early and
-- every run bottomed out at AC_MIN_RUN_MINUTES instead of the intended window.
-- See docs/superpowers/specs/2026-07-31-auto-cooling-scene-design.md amendment.
local TADO_SENSOR_ID = 33

-- Drives the door-open override (see the DOOR OVERRIDE header note and
-- docs/superpowers/specs/2026-08-05-door-override-design.md). No tunable
-- fallback like the AC_* GVs — this is wiring, not a user preference.
local DOOR_SENSOR_ID = 197   -- "DOOR living" binary sensor

-- Fallbacks used when the matching global variable is unset or unparseable.
-- Every one of these is overridable at runtime by creating the GV in HC3.
local DEFAULTS = {
    AC_RUN_MINUTES      = 30,     -- length of a run window
    AC_COOLDOWN_MINUTES = 15,     -- minimum gap between a stop and the next start
    AC_MIN_RUN_MINUTES  = 10,     -- floor below which early stop is suppressed
    AC_SETPOINT         = 22,     -- target temperature, °C
    AC_START_TEMP       = 26,     -- early-stop threshold, °C
}

-- Run-state variables this scene owns and creates on demand. Not meant to be
-- edited by hand; setting AC_UNTIL to 0 is the manual "forget the window" lever.
local STATE_GVS = { "AC_UNTIL", "AC_STARTED_AT", "AC_COOLDOWN_UNTIL" }

local TICK_SECONDS = 60

-- The QuickApp writes thermostatMode from its poll loop (default 30s) plus a
-- one-off re-poll 2s after each command, so the child still reads "Off" for a
-- moment after we start it. Without this grace period the first tick would read
-- that stale value and mistake it for the user taking over.
local OVERRIDE_GRACE_SECONDS = 120

local TAG = "SCENE141" -- used for logging output in Fibaro, do not change unless the scene id changes

-- ============================================================
-- LOGGING
-- ============================================================

local function log(msg)
    fibaro.debug(TAG, msg)
end

local function warn(msg)
    fibaro.warning(TAG, msg)
end

-- ============================================================
-- GLOBAL VARIABLE HELPERS
-- ============================================================

-- Returns nil for a variable that is missing OR blank. HC3 answers both with the
-- empty string, so the two are genuinely indistinguishable here — see gvExists()
-- for the probe that can tell them apart. Collapsing blank to nil is what makes
-- `tonumber(getGv(x)) or DEFAULT` and isEnabled()'s nil case behave.
local function getGv(name)
    local ok, value = pcall(fibaro.getGlobalVariable, name)
    if not ok or value == nil or value == "" then return nil end
    return value
end

-- The only reliable existence check: the REST API 404s on a name that does not
-- exist, where fibaro.getGlobalVariable just hands back "".
local function gvExists(name)
    local ok, existing = pcall(api.get, "/globalVariables/" .. name)
    return ok and existing ~= nil
end

local function setGv(name, value)
    value = tostring(value)
    -- Wrap in a closure so the strings are captured as upvalues; calling
    -- fibaro.setGlobalVariable directly via pcall(fn, a, b) confuses the HC3
    -- SDK argument parser on some firmwares. Same workaround as
    -- FibaroLlmInsightsBridge.lua.
    local ok, err = pcall(function()
        fibaro.setGlobalVariable(name, value)
    end)
    if not ok then
        warn("Failed to set " .. name .. ": " .. tostring(err))
    end
end

-- Create the run-state variables if they are missing, so a fresh install needs
-- no manual setup beyond AC_AUTOMATIC. Tunables are deliberately NOT created —
-- an absent tunable should fall back to DEFAULTS, not materialize as a value the
-- operator then has to maintain.
--
-- This is load-bearing, not housekeeping. fibaro.setGlobalVariable on a name that
-- does not exist is a silent no-op: no error, no throw for pcall to catch. So if
-- creation is skipped, every window this scene opens is written into the void,
-- the tick reads AC_UNTIL back as 0, decides the window is not its own, and
-- stands down one minute after start — leaving the A/C running with nothing left
-- to stop it. Re-probing after the POST rather than trusting its return value is
-- deliberate: api.post reports transport success, not that the variable landed.
local function ensureStateGvs()
    local allPresent = true
    for _, name in ipairs(STATE_GVS) do
        if not gvExists(name) then
            pcall(api.post, "/globalVariables", {
                name     = name,
                value    = "0",
                isEnum   = false,
                readOnly = false,
            })
            if gvExists(name) then
                log("Created global variable " .. name)
            else
                warn("Could not create " .. name .. " — the A/C cannot be supervised "
                    .. "without it. Create it by hand under Settings → Variables with value \"0\".")
                allPresent = false
            end
        end
    end
    return allPresent
end

-- Timestamps must round-trip through the GV store exactly, because the tick
-- compares the value it wrote against the value it reads back to decide whether
-- it still owns the window. HC3 runs Lua 5.3, where tostring() on a float of
-- this magnitude yields scientific notation ("1.7539e+09") and the comparison
-- fails. Forcing an integer keeps tostring() exact.
local function setTimestamp(name, seconds)
    setGv(name, math.floor(seconds))
end

local function gvNumber(name)
    return tonumber(getGv(name)) or 0
end

local function tunable(name)
    return tonumber(getGv(name)) or DEFAULTS[name]
end

-- Returns true/false, or nil when AC_AUTOMATIC does not exist at all. The
-- distinction matters: "false" means the operator turned the automation off,
-- nil means they never set it up, and only the latter is worth an error.
local function isEnabled()
    local raw = getGv("AC_AUTOMATIC")
    if raw == nil then return nil end
    raw = tostring(raw):lower()
    return raw == "true" or raw == "1" or raw == "yes"
end

-- ============================================================
-- DEVICE ACCESS
-- ============================================================

-- One bridge command: power on, Cool mode, and setpoint in a single LAN
-- exchange. See FibaroMideaIntegration:setCoolAndSetpoint for why this is not
-- two separate calls.
local function startAc(setpoint)
    fibaro.call(MIDEA_QA_ID, "setCoolAndSetpoint", setpoint)
end

local function stopAc()
    fibaro.call(MIDEA_QA_ID, "setThermostatMode", "Off")
end

local function tadoTemp()
    local ok, value = pcall(fibaro.getValue, TADO_SENSOR_ID, "value")
    if not ok then return nil end
    return tonumber(value)
end

-- Fails toward "closed" (false) on a read error, matching this file's existing
-- bias toward not stranding the automation over a sensor read failure — see
-- tadoTemp() above and its callers.
local function doorIsOpen()
    local ok, value = pcall(fibaro.getValue, DOOR_SENSOR_ID, "value")
    if not ok then return false end
    return value == true or value == 1 or value == "true"
end

-- thermostatMode lives on the QuickApp's temperature child, not on the parent
-- (the parent only ever gets "log"). Resolved at runtime rather than hardcoded
-- so the scene survives the child being recreated. Returning nil is not an
-- error: it only disables override detection, and the deadline still holds.
local function findAcModeDevice()
    local ok, devices = pcall(api.get, "/devices?parentId=" .. MIDEA_QA_ID)
    if not ok or type(devices) ~= "table" then
        log("Could not enumerate Midea children — override detection disabled")
        return nil
    end
    for _, device in ipairs(devices) do
        if device.type == "com.fibaro.temperatureSensor" then
            return device.id
        end
    end
    log("No temperature child found on " .. MIDEA_QA_ID .. " — override detection disabled")
    return nil
end

-- The mode names FibaroMideaIntegration actually writes (its FIBARO_MODE_MAP),
-- plus "Off". Anything outside this set is treated as "no reading", never as a
-- mode that differs from ours.
--
-- Without the whitelist an absent property reads back as "" and satisfies
-- `mode ~= nil and mode ~= "Cool"` — a manual override that never happened,
-- which releases the window WITHOUT stopping the unit. That matters here
-- specifically: thermostatMode is not a native property of the
-- com.fibaro.temperatureSensor child the QuickApp has to use (HC3 refuses
-- com.fibaro.thermostat children), so it can legitimately be missing. Reporting
-- nil disables override detection and lets the deadline stop stand, which is the
-- side to fail on.
local KNOWN_MODES = {
    Off = true, Auto = true, Cool = true, Dry = true, Heat = true, Fan = true,
}

local function acMode(deviceId)
    local ok, mode = pcall(fibaro.getValue, deviceId, "thermostatMode")
    if not ok or type(mode) ~= "string" or not KNOWN_MODES[mode] then return nil end
    return mode
end

-- ============================================================
-- WINDOW STATE TRANSITIONS
-- ============================================================

local function clearWindow()
    setTimestamp("AC_UNTIL", 0)
    setTimestamp("AC_STARTED_AT", 0)
end

-- Every stop path routes through here so the cooldown is always measured from
-- the moment the A/C actually stopped, not from when the window opened. A
-- window that ends early at minute 20 still yields a full cooldown.
local function finishWindow(reason)
    local cooldownMinutes = tunable("AC_COOLDOWN_MINUTES")
    stopAc()
    setTimestamp("AC_COOLDOWN_UNTIL", os.time() + math.floor(cooldownMinutes * 60))
    clearWindow()
    log(string.format("Stopped A/C (%s) — cooldown %d min", reason, cooldownMinutes))
end

-- ============================================================
-- TICK LOOP
-- ============================================================

-- Runs only while a window is open, so it costs nothing at idle. Rescheduled
-- from within itself; `local function` makes the self-reference resolve.
local function tick(deadline, startedAt, modeDeviceId)
    -- The window we opened is gone or has been replaced. Stand down rather than
    -- act on a deadline that is no longer authoritative.
    if gvNumber("AC_UNTIL") ~= deadline then
        log("Window no longer ours — tick standing down")
        return
    end

    local now = os.time()

    -- Manual override: the mode is not what we set, so someone else is driving.
    -- Release the window without stopping the unit and without arming a
    -- cooldown — we issued no stop, so we have no claim on what happens next.
    if modeDeviceId and (now - startedAt) >= OVERRIDE_GRACE_SECONDS then
        local mode = acMode(modeDeviceId)
        if mode ~= nil and mode ~= "Cool" then
            log("Manual override detected (mode=" .. tostring(mode) .. ") — releasing control")
            clearWindow()
            return
        end
    end

    if now >= deadline then
        finishWindow("window elapsed")
        return
    end

    -- Early stop, floored by AC_MIN_RUN_MINUTES. Cooling a room the 0.1°C needed
    -- to fall under the threshold is fast, and repeated short compressor runs are
    -- the standard way to wear out an air conditioner.
    local temp = tadoTemp()
    if temp and temp < tunable("AC_START_TEMP")
        and (now - startedAt) >= tunable("AC_MIN_RUN_MINUTES") * 60 then
        finishWindow(string.format("cooled to %.1f°C", temp))
        return
    end

    fibaro.setTimeout(TICK_SECONDS * 1000, function()
        tick(deadline, startedAt, modeDeviceId)
    end)
end

-- ============================================================
-- SCENE BODY
-- ============================================================
-- Check order is load-bearing. See the design doc for why each step sits where
-- it does; the short version is that the overdue-stop check must precede the
-- open-window check (otherwise an orphaned window is never closed), and the
-- AC_AUTOMATIC check must follow it (otherwise flipping the kill switch
-- mid-window strands the A/C running). The already-running check sits after
-- the kill switch and before START, since it is itself a reason not to
-- start — a human already has the unit running manually.

local stateGvsReady = ensureStateGvs()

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

local now      = os.time()
local deadline = gvNumber("AC_UNTIL")

-- 1. An expired window means the instance that opened it died before it could
--    stop the A/C. Whatever trigger arrives next cleans up. Deliberately ignores
--    AC_AUTOMATIC: the deadline stop always fires.
if deadline > 0 and now >= deadline then
    log("Found an overdue window — issuing the stop it never got")
    finishWindow("deadline overdue")
    return
end

-- 2. A live window is already open — do not start the A/C again. But the
--    instance that opened it may no longer exist: scene 141 has "restart": true,
--    so HC3 KILLS the running instance when the next trigger arrives, taking its
--    pending fibaro.setTimeout with it. The 12:16 sequence in the debug log shows
--    exactly that — starts at 12:16:32, 12:17:13 and 12:20:32, but the 12:16:32
--    instance's tick never fired at 12:17:32 because it had already been killed.
--    Returning here therefore hands the window to nobody.
--
--    So adopt the window rather than returning: re-arm a tick against the
--    deadline already in AC_UNTIL, making whichever instance survives the one
--    supervising it. This is deliberately not conditional on whether an earlier
--    instance is still alive — there is no way to ask HC3 that, and adopting a
--    window that already has a healthy owner is the cheap failure.
--
--    maxRunningInstances is 2, so two instances may briefly coexist and both tick
--    the same deadline. Both would then call finishWindow: a duplicate "Off" the
--    unit ignores, and a second AC_COOLDOWN_UNTIL write landing within a tick of
--    the first. That is the accepted cost — a redundant stop is recoverable, a
--    window nobody is watching is what put the A/C on all afternoon.
--
--    Not fixed by setting "restart" to false in HC3 instead: that would keep the
--    first instance alive, but it makes correctness depend on a scene checkbox
--    that an edit can silently reset, and it still loses the window across an
--    HC3 restart.
if deadline > 0 then
    -- Fall back to now if AC_STARTED_AT is unreadable: it only feeds the
    -- override grace period and the minimum-run floor, and both erring toward
    -- "too early to judge" is the safe direction. The deadline is unaffected.
    local startedAt = gvNumber("AC_STARTED_AT")
    if startedAt == 0 then startedAt = now end

    log(string.format("Adopting the open window — %d min left",
        math.ceil((deadline - now) / 60)))

    local adoptedModeDevice = findAcModeDevice()
    fibaro.setTimeout(TICK_SECONDS * 1000, function()
        tick(deadline, startedAt, adoptedModeDevice)
    end)
    return
end

-- Door just closed: resume monitoring only. sourceTrigger (the same
-- device-vs-other-trigger idiom used above) is what lets this execution — specifically caused by
-- the door changing — exit without making a start decision, while a
-- coincidental temperature-triggered execution that happens to run while the
-- door is already closed is NOT suppressed by this branch. Placed after
-- overdue-window recovery and window adoption (not right after the door-open
-- check) so that a door-close trigger arriving via a restart:true instance
-- kill still adopts/re-arms an already-open window instead of orphaning it —
-- this branch only ever suppresses the START decision below, never recovery.
if sourceTrigger and sourceTrigger.type == "device" and sourceTrigger.deviceID == DOOR_SENSOR_ID then
    log("Door closed — resuming monitoring, not forcing a start")
    return
end

-- 3. Cooldown.
local cooldownUntil = gvNumber("AC_COOLDOWN_UNTIL")
if now < cooldownUntil then
    log(string.format("In cooldown for another %d min", math.ceil((cooldownUntil - now) / 60)))
    return
end

-- 4. Kill switch. Start-gate only — never reached with a window open.
if not enabled then
    log("AC_AUTOMATIC is not true — automation disabled")
    return
end

-- 5. Already running, but not by us. AC_UNTIL is 0 here (step 2 would have
--    caught a live window otherwise), so if the unit is already in Cool mode
--    someone started it by hand — the remote, another scene, whatever. The
--    mid-window override check further down already treats a human switching
--    modes as the user's explicit intent and backs off without stopping
--    anything; this is the same rule applied on the other side of the START
--    boundary, where a human got there first. Claiming the window here would
--    re-command a unit that's already doing what it should, then cut it off
--    on a schedule the user never asked for — exactly the bug this guards.
--    Arm the cooldown anyway so a still-hot room doesn't re-evaluate this
--    every trigger; the manual session is not this scene's to supervise.
local modeDeviceId = findAcModeDevice()
if modeDeviceId and acMode(modeDeviceId) == "Cool" then
    log("A/C already running outside this scene — leaving it under manual control")
    setTimestamp("AC_COOLDOWN_UNTIL", now + math.floor(tunable("AC_COOLDOWN_MINUTES") * 60))
    return
end

-- 6. Start.
local runMinutes  = tunable("AC_RUN_MINUTES")
local setpoint    = tunable("AC_SETPOINT")
-- math.floor keeps this an integer even if AC_RUN_MINUTES is set to something
-- like "30.5" — see setTimestamp for why that matters.
local newDeadline = now + math.floor(runMinutes * 60)

-- Claim the window BEFORE touching the A/C, and prove the claim stuck. Starting
-- first and recording afterwards is the ordering that fails open: if the write
-- is lost the unit is already running and nothing is left holding a deadline.
-- This way a lost write costs a missed cooling cycle, not an A/C that runs until
-- someone notices. The read-back is not paranoia about latency — it is the only
-- way to detect a no-op write, which is what a missing variable produces.
setTimestamp("AC_STARTED_AT", now)
setTimestamp("AC_UNTIL", newDeadline)

if not stateGvsReady or gvNumber("AC_UNTIL") ~= newDeadline then
    warn("Refusing to start: AC_UNTIL did not persist, so the run window could not "
        .. "be recorded and the stop could not be guaranteed. Check that AC_UNTIL, "
        .. "AC_STARTED_AT and AC_COOLDOWN_UNTIL exist under Settings → Variables.")
    return
end

startAc(setpoint)
log(string.format("Started A/C at %.1f°C for %d min", setpoint, runMinutes))

-- First tick is armed rather than run inline, so the AC_UNTIL write above has
-- settled before the tick reads it back and compares. An inline first tick could
-- read a stale value, stand down, and orphan the window it just opened.
-- modeDeviceId was already resolved by the manual-control check above (step 5).
fibaro.setTimeout(TICK_SECONDS * 1000, function()
    tick(newDeadline, now, modeDeviceId)
end)
