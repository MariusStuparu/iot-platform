-- Offline harness for FibaroHomePresence.lua — see fibaro/tests/README.md.
--
-- Run from the repo root:  just test-lua
-- Point it at another copy: lua fibaro/tests/home_presence_harness.lua /path/to/scene.lua
--
-- The scene uses hub.* (not fibaro.*) — stub only hub here, plus os.date
-- since the scene calls the real stdlib function directly (not through hub)
-- to read the current time; the sandbox substitutes a fixed opts.now so
-- day/night decisions are deterministic. One w.run() is one scene trigger,
-- same convention as the autocool harness.

local SCENE = arg[1] or "fibaro/FibaroHomePresence.lua"

local function newWorld(opts)
  opts = opts or {}
  local w = {
    gvValues     = opts.gv_values or {},  -- [name] = current value; shared by get/set, like real HC3
    alerts       = {},                    -- {kind, userIds, message}
    profileCalls = {},                    -- {id, action}
    logs         = {},
  }

  local hub = {}

  function hub.debug(tag, msg) table.insert(w.logs, {kind = "debug", msg = msg}) end

  function hub.getGlobalVariable(name)
    return w.gvValues[name] or ""  -- HC3: missing variable reads back ""
  end

  function hub.setGlobalVariable(name, value)
    w.gvValues[name] = value
  end

  function hub.alert(kind, userIds, message)
    table.insert(w.alerts, {kind = kind, userIds = userIds, message = message})
  end

  function hub.profile(id, action)
    table.insert(w.profileCalls, {id = id, action = action})
  end

  local os_stub = { date = function(_) return opts.now or "12:00" end }

  w.env = {
    hub = hub,
    os = os_stub,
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
    for name, value in pairs(w.gvValues) do
      print(string.format("  GV %s = %s", name, tostring(value)))
    end
    for _, a in ipairs(w.alerts) do
      print(string.format("  ALERT %s: %s", a.kind, a.message))
    end
    for _, p in ipairs(w.profileCalls) do
      print(string.format("  PROFILE %s %s", tostring(p.id), p.action))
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
  check("person_a_is_home set to no", w.gvValues["person_a_is_home"] == "no", tostring(w.gvValues["person_a_is_home"]))
  check("exactly one alert", #w.alerts == 1, tostring(#w.alerts))
  check("message is 'Person A left'", w.alerts[1] and w.alerts[1].message == "Person A left", w.alerts[1] and w.alerts[1].message)
  if failures > 0 then w.dump("person_a leaves") end
end

print("\n== 2. Person A enters: gv set to yes, correct message ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 2, value = "enter"}})
  w.run()
  check("person_a_is_home set to yes", w.gvValues["person_a_is_home"] == "yes", tostring(w.gvValues["person_a_is_home"]))
  check("message is 'Person A is home'", w.alerts[1] and w.alerts[1].message == "Person A is home", w.alerts[1] and w.alerts[1].message)
end

print("\n== 3. Person B leaves: correct gv and message (distinct from Person A) ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 59, value = "leave"}})
  w.run()
  check("person_b_is_home set to no", w.gvValues["person_b_is_home"] == "no", tostring(w.gvValues["person_b_is_home"]))
  check("person_a_is_home untouched", w.gvValues["person_a_is_home"] == nil)
  check("message is 'Person B left'", w.alerts[1] and w.alerts[1].message == "Person B left", w.alerts[1] and w.alerts[1].message)
end

print("\n== 4. Person B enters: correct gv and message ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 59, value = "enter"}})
  w.run()
  check("person_b_is_home set to yes", w.gvValues["person_b_is_home"] == "yes", tostring(w.gvValues["person_b_is_home"]))
  check("message is 'Person B is home'", w.alerts[1] and w.alerts[1].message == "Person B is home", w.alerts[1] and w.alerts[1].message)
end

print("\n== 5. Notification list includes the configured recipient(s) every time ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 2, value = "leave"}})
  w.run()
  local ids = w.alerts[1] and w.alerts[1].userIds
  check("userIds is {2}", ids and ids[1] == 2 and ids[2] == nil, ids and tostring(ids[1]))
end

print("\n== 6. Unknown user id: no-op, logged, no gv write, no alert, no profile call ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 999, value = "leave"}})
  w.run()
  check("no gv written", next(w.gvValues) == nil)
  check("no alert sent", #w.alerts == 0)
  check("no profile call", #w.profileCalls == 0)
  check("skip was logged", (function()
    for _, l in ipairs(w.logs) do if l.msg and l.msg:find("unknown user id") then return true end end
    return false
  end)())
end

print("\n== 7. Unknown trigger value: no-op, logged, no profile call ==")
do
  local w = newWorld({source_trigger = {type = "location", id = 2, value = "dwell"}})
  w.run()
  check("no gv written", next(w.gvValues) == nil)
  check("no alert sent", #w.alerts == 0)
  check("no profile call", #w.profileCalls == 0)
  check("skip was logged", (function()
    for _, l in ipairs(w.logs) do if l.msg and l.msg:find("unknown location value") then return true end end
    return false
  end)())
end

print("\n== 8. Non-location trigger type: no-op ==")
do
  local w = newWorld({source_trigger = {type = "device", id = 201, value = true}})
  w.run()
  check("no gv written", next(w.gvValues) == nil)
  check("no alert sent", #w.alerts == 0)
  check("no profile call", #w.profileCalls == 0)
end

print("\n== 9. Nil sourceTrigger (e.g. manual run): no-op, no crash ==")
do
  local w = newWorld({source_trigger = nil})
  local ok = w.run()
  check("scene ran without error", ok == true)
  check("no gv written", next(w.gvValues) == nil)
  check("no alert sent", #w.alerts == 0)
end

print("\n== 10. Last person leaves: away profile activated ==")
do
  local w = newWorld({
    gv_values = {person_a_is_home = "yes", person_b_is_home = "no"},
    source_trigger = {type = "location", id = 2, value = "leave"},
    now = "12:00",
  })
  w.run()
  check("exactly one profile call", #w.profileCalls == 1, tostring(#w.profileCalls))
  check("away profile (2) activated", w.profileCalls[1] and w.profileCalls[1].id == 2, w.profileCalls[1] and tostring(w.profileCalls[1].id))
  if failures > 0 then w.dump("last person leaves") end
end

print("\n== 11. One person leaves but the other stays home: re-evaluates day/night, not just left alone ==")
do
  local w = newWorld({
    gv_values = {person_a_is_home = "yes", person_b_is_home = "yes"},
    source_trigger = {type = "location", id = 2, value = "leave"},
    now = "23:00",  -- night
  })
  w.run()
  check("person_a marked away", w.gvValues["person_a_is_home"] == "no")
  check("person_b still marked home", w.gvValues["person_b_is_home"] == "yes")
  check("exactly one profile call", #w.profileCalls == 1, tostring(#w.profileCalls))
  check("night profile (4) activated, not away", w.profileCalls[1] and w.profileCalls[1].id == 4, w.profileCalls[1] and tostring(w.profileCalls[1].id))
end

print("\n== 12. Someone arrives during the day: home profile activated ==")
do
  local w = newWorld({
    source_trigger = {type = "location", id = 2, value = "enter"},
    now = "15:30",
  })
  w.run()
  check("home profile (1) activated", w.profileCalls[1] and w.profileCalls[1].id == 1, w.profileCalls[1] and tostring(w.profileCalls[1].id))
end

print("\n== 13. Someone arrives at night: night profile activated ==")
do
  local w = newWorld({
    source_trigger = {type = "location", id = 2, value = "enter"},
    now = "23:30",
  })
  w.run()
  check("night profile (4) activated", w.profileCalls[1] and w.profileCalls[1].id == 4, w.profileCalls[1] and tostring(w.profileCalls[1].id))
end

print("\n== 14. Midnight wrap-around: 00:30 still counts as night ==")
do
  local w = newWorld({
    source_trigger = {type = "location", id = 2, value = "enter"},
    now = "00:30",
  })
  w.run()
  check("night profile (4) activated past midnight", w.profileCalls[1] and w.profileCalls[1].id == 4, w.profileCalls[1] and tostring(w.profileCalls[1].id))
end

print("\n== 15. Boundary times: night_time itself is night, morning_time itself is day ==")
do
  -- The window is pinned here rather than taken from the scene's DEFAULT_NIGHT_TIME
  -- (23:00): this section tests the boundary rule, not the default's value.
  local window = {night_time = "22:00", morning_time = "07:00"}
  local w1 = newWorld({source_trigger = {type = "location", id = 2, value = "enter"}, now = "22:00", gv_values = window})
  w1.run()
  check("22:00 (== night_time) is night", w1.profileCalls[1] and w1.profileCalls[1].id == 4)

  local w2 = newWorld({source_trigger = {type = "location", id = 2, value = "enter"}, now = "07:00", gv_values = window})
  w2.run()
  check("07:00 (== morning_time) is day", w2.profileCalls[1] and w2.profileCalls[1].id == 1)

  local w3 = newWorld({source_trigger = {type = "location", id = 2, value = "enter"}, now = "21:59", gv_values = window})
  w3.run()
  check("21:59 (just before night_time) is day", w3.profileCalls[1] and w3.profileCalls[1].id == 1)
end

print("\n== 16. Custom night_time/morning_time global variables override the defaults ==")
do
  local w = newWorld({
    gv_values = {night_time = "20:00", morning_time = "09:00"},
    source_trigger = {type = "location", id = 2, value = "enter"},
    now = "20:30",  -- night under the custom window, day under the 23:00 default
  })
  w.run()
  check("night profile (4) activated using the custom night_time", w.profileCalls[1] and w.profileCalls[1].id == 4, w.profileCalls[1] and tostring(w.profileCalls[1].id))
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
