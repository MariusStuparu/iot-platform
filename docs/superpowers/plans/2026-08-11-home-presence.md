# FibaroHomePresence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace 4 HC3 block scenes (per-person geofence enter/leave) with a single Lua scene that branches on `sourceTrigger` and is trivially extensible to more people.

**Architecture:** One scene file (`fibaro/FibaroHomePresence.lua`) following the config-at-top + `sourceTrigger`-guard pattern already used by `fibaro/FibaroSmokeAlert.lua`. One offline test harness (`fibaro/tests/home_presence_harness.lua`) following `fibaro/tests/smoke_alert_harness.lua`, picked up automatically by `just test-lua` (globs `fibaro/tests/*_harness.lua`).

**Tech Stack:** Lua (HC3 runs 5.3; local harness runs under Lua 5.5 — see `fibaro/tests/README.md` for the known gap). `hub.*` namespace (matches the user's existing converted example, not `fibaro.*`).

## Global Constraints

- Design doc: `docs/superpowers/specs/2026-08-11-home-presence-design.md` — read it for the full behavior spec, this plan implements it verbatim.
- `PEOPLE` config: `[2] = {gv="person_a_is_home", name="Person A"}`, `[59] = {gv="person_b_is_home", name="Person B"}`.
- `NOTIFY_USER_IDS = {2, 59}` — same list for all 4 events.
- Leave message: `"<Name> left"`. Enter message: `"<Name> is home"`.
- Unknown/missing `sourceTrigger`, unknown `trigger.id`, or unknown `trigger.value` → log via `hub.debug` and no-op. Never call `setGlobalVariable`/`alert` on an unrecognized input.
- No git operations (commits) — the user's global instructions prohibit the agent from running git. Leave files staged in the working tree.

---

### Task 1: Scene + harness

**Files:**
- Create: `fibaro/FibaroHomePresence.lua`
- Create: `fibaro/tests/home_presence_harness.lua`

**Interfaces:**
- Consumes: HC3 globals `sourceTrigger` (implicit, ACTION-block only) and `hub.*` (`hub.debug`, `hub.setGlobalVariable`, `hub.alert`) — both stubbed by the harness, not implemented in this task.
- Produces: nothing consumed by later tasks — this is the only task.

- [ ] **Step 1: Write `fibaro/FibaroHomePresence.lua`**

```lua
--[[
    FibaroHomePresence — HC3 Lua Scene
    Tracks household members' geofence enter/leave events: mirrors each into
    a global variable and sends a push notification. Replaces one block scene
    per person per direction with a single scene driven by a config table.

    Design doc: docs/superpowers/specs/2026-08-11-home-presence-design.md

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
      5. Delete the old block scenes once this one is verified.

    ── ADDING A PERSON ─────────────────────────────────────────
    Add one entry to PEOPLE with their HC3 user id, then add their two
    location conditions (enter + leave) to this scene's trigger list in the
    HC3 UI. No new scene, no code changes beyond the config table.

    Regression tests: fibaro/tests/home_presence_harness.lua (`just test-lua`).
--]]

-- ============================================================
-- CONFIGURATION — edit these values
-- ============================================================

local PEOPLE = {
    [2]  = { gv = "person_a_is_home", name = "Person A" },
    [59] = { gv = "person_b_is_home",  name = "Person B" },
}

local NOTIFY_USER_IDS = {2, 59}  -- push notification recipients, all 4 events

-- ============================================================
-- SCENE BODY
-- ============================================================

local trigger = sourceTrigger
if trigger == nil or trigger.type ~= "location" then
    hub.debug("FibaroHomePresence", "Skipping: no location sourceTrigger")
    return
end

local person = PEOPLE[trigger.id]
if person == nil then
    hub.debug("FibaroHomePresence", "Skipping: unknown user id " .. tostring(trigger.id))
    return
end

if trigger.value == "leave" then
    hub.setGlobalVariable(person.gv, "no")
    hub.alert("push", NOTIFY_USER_IDS, person.name .. " left")
elseif trigger.value == "enter" then
    hub.setGlobalVariable(person.gv, "yes")
    hub.alert("push", NOTIFY_USER_IDS, person.name .. " is home")
else
    hub.debug("FibaroHomePresence", "Skipping: unknown location value " .. tostring(trigger.value))
end
```

- [ ] **Step 2: Write `fibaro/tests/home_presence_harness.lua`**

```lua
-- Offline harness for FibaroHomePresence.lua — see fibaro/tests/README.md.
--
-- Run from the repo root:  just test-lua
-- Point it at another copy: lua fibaro/tests/home_presence_harness.lua /path/to/scene.lua
--
-- The scene uses hub.* (not fibaro.*) — stub only hub here. One w.run() is
-- one scene trigger, same convention as the smoke-alert and autocool
-- harnesses.

local SCENE = arg[1] or "fibaro/FibaroHomePresence.lua"

local function newWorld(opts)
  opts = opts or {}
  local w = {
    gvWrites = {},  -- [name] = last value written
    alerts   = {},  -- {kind, userIds, message}
    logs     = {},
  }

  local hub = {}

  function hub.debug(tag, msg) table.insert(w.logs, {kind = "debug", msg = msg}) end

  function hub.setGlobalVariable(name, value)
    w.gvWrites[name] = value
  end

  function hub.alert(kind, userIds, message)
    table.insert(w.alerts, {kind = kind, userIds = userIds, message = message})
  end

  w.env = {
    hub = hub,
    ipairs = ipairs, pairs = pairs, tostring = tostring, print = print,
    sourceTrigger = opts.source_trigger,
  }

  function w.run()
    local chunk, err = loadfile(SCENE, "t", w.env)
    if not chunk then error("load failed: " .. tostring(err)) end
    local ok, rerr = pcall(chunk)
    if not ok then table.insert(w.logs, {kind = "ERROR", msg = tostring(rerr)}) end
    return ok
  end

  function w.dump(label)
    print("--- " .. label .. " ---")
    for _, l in ipairs(w.logs) do print(string.format("  [%s] %s", l.kind, l.msg)) end
    for name, value in pairs(w.gvWrites) do
      print(string.format("  GV %s = %s", name, tostring(value)))
    end
    for _, a in ipairs(w.alerts) do
      print(string.format("  ALERT %s: %s", a.kind, a.message))
    end
  end

  return w
end

-- ============================================================
-- TESTS
-- ============================================================

local failures, passes = 0, 0
local function check(name, cond, detail)
  if cond then
    passes = passes + 1
    print("  PASS  " .. name)
  else
    failures = failures + 1
    print("  FAIL  " .. name .. (detail and ("  -> " .. detail) or ""))
  end
end

print("\n== 1. Person A leaves: gv set to no, correct message ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 2, value = "leave"}})
  w.run()
  check("person_a_is_home set to no", w.gvWrites["person_a_is_home"] == "no", tostring(w.gvWrites["person_a_is_home"]))
  check("exactly one alert", #w.alerts == 1, tostring(#w.alerts))
  check("message is 'Person A left'", w.alerts[1] and w.alerts[1].message == "Person A left", w.alerts[1] and w.alerts[1].message)
  if failures > 0 then w.dump("person_a leaves") end
end

print("\n== 2. Person A enters: gv set to yes, correct message ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 2, value = "enter"}})
  w.run()
  check("person_a_is_home set to yes", w.gvWrites["person_a_is_home"] == "yes", tostring(w.gvWrites["person_a_is_home"]))
  check("message is 'Person A is home'", w.alerts[1] and w.alerts[1].message == "Person A is home", w.alerts[1] and w.alerts[1].message)
end

print("\n== 3. Person B leaves: correct gv and message (distinct from Person A) ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 59, value = "leave"}})
  w.run()
  check("person_b_is_home set to no", w.gvWrites["person_b_is_home"] == "no", tostring(w.gvWrites["person_b_is_home"]))
  check("person_a_is_home untouched", w.gvWrites["person_a_is_home"] == nil)
  check("message is 'Person B left'", w.alerts[1] and w.alerts[1].message == "Person B left", w.alerts[1] and w.alerts[1].message)
end

print("\n== 4. Person B enters: correct gv and message ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 59, value = "enter"}})
  w.run()
  check("person_b_is_home set to yes", w.gvWrites["person_b_is_home"] == "yes", tostring(w.gvWrites["person_b_is_home"]))
  check("message is 'Person B is home'", w.alerts[1] and w.alerts[1].message == "Person B is home", w.alerts[1] and w.alerts[1].message)
end

print("\n== 5. Notification list includes both household members every time ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 2, value = "leave"}})
  w.run()
  local ids = w.alerts[1] and w.alerts[1].userIds
  check("userIds is {2, 59}", ids and ids[1] == 2 and ids[2] == 59, ids and (ids[1] .. "," .. tostring(ids[2])))
end

print("\n== 6. Unknown user id: no-op, logged, no gv write, no alert ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 999, value = "leave"}})
  w.run()
  check("no gv written", next(w.gvWrites) == nil)
  check("no alert sent", #w.alerts == 0)
  check("skip was logged", (function()
    for _, l in ipairs(w.logs) do if l.msg and l.msg:find("unknown user id") then return true end end
    return false
  end)())
end

print("\n== 7. Unknown trigger value: no-op, logged ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 2, value = "dwell"}})
  w.run()
  check("no gv written", next(w.gvWrites) == nil)
  check("no alert sent", #w.alerts == 0)
  check("skip was logged", (function()
    for _, l in ipairs(w.logs) do if l.msg and l.msg:find("unknown location value") then return true end end
    return false
  end)())
end

print("\n== 8. Non-location trigger type: no-op ==")
do
  local w = newWorld({source_trigger = {type = "device", id = 201, value = true}})
  w.run()
  check("no gv written", next(w.gvWrites) == nil)
  check("no alert sent", #w.alerts == 0)
end

print("\n== 9. Nil sourceTrigger (e.g. manual run): no-op, no crash ==")
do
  local w = newWorld({source_trigger = nil})
  local ok = w.run()
  check("scene ran without error", ok == true)
  check("no gv written", next(w.gvWrites) == nil)
  check("no alert sent", #w.alerts == 0)
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
```

- [ ] **Step 3: Run the harness directly and verify all checks pass**

Run: `lua fibaro/tests/home_presence_harness.lua`
Expected: 9 test groups, every line `PASS`, final line `N passed, 0 failed`, exit code 0.

- [ ] **Step 4: Run the full suite to confirm no regressions and pickup by the glob**

Run: `just test-lua`
Expected: `── fibaro/tests/home_presence_harness.lua` appears in the output alongside the existing harnesses, and the run ends without a non-zero exit.

- [ ] **Step 5: Update `fibaro/tests/README.md`**

Add a short section (matching the existing `## autocool_harness.lua` style) describing what `home_presence_harness.lua` covers: the 9 scenarios above, and that it stubs `hub.*` rather than `fibaro.*` since the scene under test uses that namespace.

- [ ] **Step 6: Commit**

Per the user's global instructions, the agent does not run git commands. Leave the three files (scene, harness, README update) unstaged for the user to review and commit.
