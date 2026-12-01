--[[
    FibaroHomePresence — HC3 Lua Scene
    Tracks household members' geofence enter/leave events: mirrors each into
    a global variable, sends a push notification, and switches the HC3
    profile (away / home / night) based on who's home and time of day.
    Replaces one block scene per person per direction with a single scene
    driven by a config table.

    Design docs:
      docs/superpowers/specs/2026-08-11-home-presence-design.md
      docs/superpowers/specs/2026-08-11-home-presence-profile-switching-design.md

    ── SETUP IN HC3 ────────────────────────────────────────────
      1. Create a new scene → choose "Lua" type.
      2. In the Trigger section, add one "location" condition per person per
         direction, all isTrigger = true, operator = "any" across all of
         them — copy each one from the block scene it replaces. A location
         condition/trigger carries `id` = HC3 user id and `value` =
         "enter" | "leave".
      3. Paste this script into the Lua editor.
      4. Confirm every global variable named in PEOPLE below already exists
         (Settings → Variables) — hub.setGlobalVariable on a variable that
         doesn't exist yet is a silent no-op, it will not create it.
      5. Optionally create "night_time" / "morning_time" global variables
         (HH:MM strings, e.g. "22:00" / "07:00") — see DEFAULT_NIGHT_TIME /
         DEFAULT_MORNING_TIME below for what's used when they're absent.
      6. Delete the old block scenes once this one is verified.

    ── ADDING A PERSON ─────────────────────────────────────────
    Add one entry to PEOPLE with their HC3 user id, then add their two
    location conditions (enter + leave) to this scene's trigger list in the
    HC3 UI. No new scene, no code changes beyond the config table — they're
    automatically included in the away/home/night aggregation below.

    ── PROFILE SWITCHING ────────────────────────────────────────
    Runs after every recognized leave/enter event, not just on the branch
    that literally changed: if nobody in PEOPLE is home, activate
    PROFILE_AWAY; otherwise activate PROFILE_NIGHT or PROFILE_HOME depending
    on whether the current time falls inside the night_time..morning_time
    window. This also re-evaluates on a leave that still leaves someone else
    home (e.g. Person A leaves at night, Person B stays) — see the profile
    switching design doc for why that's better than gating the day/night
    check on enter events only.

    Regression tests: fibaro/tests/home_presence_harness.lua (`just test-lua`).
--]]

-- ============================================================
-- CONFIGURATION — edit these values
-- ============================================================

local PEOPLE = {
    [2]  = { gv = "person_a_is_home", name = "Person A" },
    [59] = { gv = "person_b_is_home",  name = "Person B" },
}

-- push notification recipients, all 4 events
-- { [ NOTIFICATION_TYPE ] = USER_ID, }
local NOTIFY_USER_IDS = {[1] = 2, }

local PROFILE_AWAY  = 2
local PROFILE_HOME  = 1
local PROFILE_NIGHT = 4

-- used only if the "night_time" / "morning_time" global variables don't exist
local DEFAULT_NIGHT_TIME   = "23:00"
local DEFAULT_MORNING_TIME = "07:00"

-- ============================================================
-- HELPERS
-- ============================================================

local function anyoneHome()
    for _, p in pairs(PEOPLE) do
        if hub.getGlobalVariable(p.gv) == "yes" then
            return true
        end
    end
    return false
end

local function isNightTime()
    local nightTime = hub.getGlobalVariable("night_time")
    local morningTime = hub.getGlobalVariable("morning_time")
    if nightTime == "" then nightTime = DEFAULT_NIGHT_TIME end
    if morningTime == "" then morningTime = DEFAULT_MORNING_TIME end

    local now = os.date("%H:%M")
    return now >= nightTime or now < morningTime
end

local function updateProfile()
    if not anyoneHome() then
        hub.debug("SCENE157", "Nobody home — activating away profile")
        hub.profile(PROFILE_AWAY, "activateProfile")
        return
    end

    if isNightTime() then
        hub.debug("SCENE157", "Someone home, night time — activating night profile")
        hub.profile(PROFILE_NIGHT, "activateProfile")
    else
        hub.debug("SCENE157", "Someone home, day time — activating home profile")
        hub.profile(PROFILE_HOME, "activateProfile")
    end
end

-- ============================================================
-- SCENE BODY
-- ============================================================

local trigger = sourceTrigger
if trigger == nil or trigger.type ~= "location" then
    hub.debug("SCENE157", "Skipping: no location sourceTrigger")
    return
end

local person = PEOPLE[trigger.id]
if person == nil then
    hub.debug("SCENE157", "Skipping: unknown user id " .. tostring(trigger.id))
    return
end

if trigger.value == "leave" then
    hub.setGlobalVariable(person.gv, "no")
    hub.alert("push", NOTIFY_USER_IDS, person.name .. " left")
    updateProfile()
elseif trigger.value == "enter" then
    hub.setGlobalVariable(person.gv, "yes")
    hub.alert("push", NOTIFY_USER_IDS, person.name .. " is home")
    updateProfile()
else
    hub.debug("SCENE157", "Skipping: unknown location value " .. tostring(trigger.value))
end
