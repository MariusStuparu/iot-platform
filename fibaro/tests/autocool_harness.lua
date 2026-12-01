-- Offline harness for FibaroAutoCooling.lua — see fibaro/tests/README.md.
--
-- Run from the repo root:  just test-lua      (or: lua fibaro/tests/autocool_harness.lua)
-- Point it at another copy: lua fibaro/tests/autocool_harness.lua /path/to/scene.lua
--
-- The scene is a plain chunk with no entry point, so it is loaded into a sandbox
-- env and simply executed — one w.run() is one scene trigger. The stubs below
-- reproduce the three HC3 behaviours that caused the 2026-07-31 "A/C never
-- stops" bug, each of which is invisible from the code alone:
--
--   * fibaro.getGlobalVariable on a MISSING variable returns "" — not nil. Any
--     existence check built on it reports "present" for a variable that is not.
--   * fibaro.setGlobalVariable on a MISSING variable is a silent no-op. It does
--     not raise, so pcall cannot catch it and the caller believes it wrote.
--   * api.get("/globalVariables/<missing>") returns nil (REST answers 404) —
--     the one call that CAN tell absence from emptiness.
--
-- Keep these faithful. Weakening a stub to make a test pass reintroduces exactly
-- the blind spot this file exists to cover.

local SCENE = arg[1] or "fibaro/FibaroAutoCooling.lua"

local function newWorld(opts)
  opts = opts or {}
  local w = {
    clock   = opts.start_time or 1785500000,
    gvs     = {},          -- name -> string value  (absent key == variable does not exist)
    timers  = {},          -- {at=<clock>, fn=}
    calls   = {},          -- fibaro.call log
    logs    = {},
    devices = opts.devices or {},   -- [id] = {prop = value}
    children = opts.children or {}, -- api.get("/devices?parentId=..") result
  }

  for name, value in pairs(opts.gvs or {}) do w.gvs[name] = value end

  local fibaro = {}

  function fibaro.getGlobalVariable(name)
    -- HC3 hands back "" for a variable that does not exist.
    return w.gvs[name] or ""
  end

  function fibaro.setGlobalVariable(name, value)
    -- HC3 silently drops writes to a variable that was never created.
    if w.gvs[name] == nil then
      table.insert(w.logs, {t = w.clock, kind = "DROPPED_WRITE", msg = name})
      return
    end
    w.gvs[name] = tostring(value)
  end

  function fibaro.setTimeout(ms, fn)
    table.insert(w.timers, {at = w.clock + ms / 1000, fn = fn})
  end

  function fibaro.call(id, method, ...)
    table.insert(w.calls, {t = w.clock, id = id, method = method, args = {...}})
  end

  function fibaro.getValue(id, prop)
    local dev = w.devices[id]
    if not dev then error("no such device " .. tostring(id)) end
    return dev[prop]
  end

  function fibaro.debug(tag, msg)   table.insert(w.logs, {t = w.clock, kind = "debug", msg = msg}) end
  function fibaro.warning(tag, msg) table.insert(w.logs, {t = w.clock, kind = "warn",  msg = msg}) end

  local api = {}

  function api.get(path)
    local name = path:match("^/globalVariables/(.+)$")
    if name then
      if w.gvs[name] == nil then return nil end   -- REST 404
      return {name = name, value = w.gvs[name]}
    end
    if path:match("^/devices%?parentId=") then return w.children end
    return nil
  end

  function api.post(path, body)
    if path == "/globalVariables" and body and body.name then
      if w.gvs[body.name] ~= nil then error("already exists") end
      if opts.block_gv_create then error("creation blocked") end
      w.gvs[body.name] = tostring(body.value)
      return body
    end
    return nil
  end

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

  -- Advance the clock, firing due timers in order.
  function w.advance(seconds)
    local target = w.clock + seconds
    while true do
      local nextIdx, nextAt
      for i, t in ipairs(w.timers) do
        if t.at <= target and (nextAt == nil or t.at < nextAt) then nextIdx, nextAt = i, t.at end
      end
      if not nextIdx then break end
      local timer = table.remove(w.timers, nextIdx)
      w.clock = timer.at
      timer.fn()
    end
    w.clock = target
  end

  function w.run()
    local chunk, err = loadfile(SCENE, "t", w.env)
    if not chunk then error("load failed: " .. tostring(err)) end
    local ok, rerr = pcall(chunk)
    if not ok then table.insert(w.logs, {t = w.clock, kind = "ERROR", msg = tostring(rerr)}) end
    return ok
  end

  -- HC3 scene 141 has "restart": true, so a new trigger KILLS the running
  -- instance before starting over. Every pending fibaro.setTimeout dies with it.
  function w.retrigger()
    w.timers = {}
    return w.run()
  end

  function w.methodCalls(method)
    local out = {}
    for _, c in ipairs(w.calls) do if c.method == method then table.insert(out, c) end end
    return out
  end

  function w.dump(label)
    print("--- " .. label .. " ---")
    for _, l in ipairs(w.logs) do
      print(string.format("  +%5ds [%s] %s", l.t - (opts.start_time or 1785500000), l.kind, l.msg))
    end
    for _, c in ipairs(w.calls) do
      print(string.format("  +%5ds CALL %d:%s(%s)", c.t - (opts.start_time or 1785500000),
            c.id, c.method, tostring(c.args[1])))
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

-- The live setup at the time of the bug report: tunables + AC_AUTOMATIC exist,
-- the three run-state variables do not.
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

print("\n== 1. A 30-minute window ends with a stop ==")
do
  local w = newWorld(liveSetup())
  w.run()
  check("A/C started", #w.methodCalls("setCoolAndSetpoint") == 1)
  check("AC_UNTIL created and persisted",
        w.gvs.AC_UNTIL ~= nil and tonumber(w.gvs.AC_UNTIL or "-1") == 1785500000 + 1800,
        tostring(w.gvs.AC_UNTIL))

  w.advance(29 * 60)
  check("still running at 29 min", #w.methodCalls("setThermostatMode") == 0)

  w.advance(2 * 60)
  local stops = w.methodCalls("setThermostatMode")
  check("stopped after the window elapsed", #stops == 1 and stops[1].args[1] == "Off")
  check("stop landed within a tick of 30 min",
        stops[1] and stops[1].t - 1785500000 >= 1800 and stops[1].t - 1785500000 <= 1860,
        stops[1] and tostring(stops[1].t - 1785500000))
  check("cooldown armed", tonumber(w.gvs.AC_COOLDOWN_UNTIL or "0") > 0)
  check("window cleared", tonumber(w.gvs.AC_UNTIL or "-1") == 0)
  if failures > 0 then w.dump("window elapsed") end
end

print("\n== 2. Missing thermostatMode is not a manual override ==")
do
  -- Device 110 genuinely has no thermostatMode (HC3 rejects thermostat children),
  -- and the QuickApp's state poll is 404ing, so nothing will ever populate it.
  local w = newWorld(liveSetup())
  w.run()
  w.advance(20 * 60)
  check("no premature release", tonumber(w.gvs.AC_UNTIL or "-1") > 0)
  w.advance(11 * 60)
  check("deadline stop still issued", #w.methodCalls("setThermostatMode") == 1)
end

print("\n== 3. A real manual override still releases control ==")
do
  local w = newWorld(liveSetup())
  w.run()
  w.devices[110].thermostatMode = "Heat"   -- somebody grabbed the unit
  w.advance(5 * 60)
  check("window released", tonumber(w.gvs.AC_UNTIL or "-1") == 0)
  check("no stop issued on override", #w.methodCalls("setThermostatMode") == 0)
  check("no cooldown armed on override", tonumber(w.gvs.AC_COOLDOWN_UNTIL or "-1") == 0)
end

print("\n== 4. Early stop respects the minimum run ==")
do
  local w = newWorld(liveSetup())
  w.run()
  w.devices[33].value = 24.0                -- room cooled immediately
  w.advance(5 * 60)
  check("no stop before AC_MIN_RUN_MINUTES", #w.methodCalls("setThermostatMode") == 0)
  w.advance(6 * 60)
  check("early stop after the floor", #w.methodCalls("setThermostatMode") == 1)
end

print("\n== 5. Re-trigger during an open window does not restart the A/C ==")
do
  local w = newWorld(liveSetup())
  w.run()
  w.advance(60)
  w.run()                                   -- second trigger, as HC3 does
  w.run()
  check("only one start", #w.methodCalls("setCoolAndSetpoint") == 1,
        tostring(#w.methodCalls("setCoolAndSetpoint")))
end

print("\n== 6. Unpersistable state refuses to start the A/C ==")
do
  local w = newWorld(liveSetup({block_gv_create = true}))
  w.run()
  check("A/C not started", #w.methodCalls("setCoolAndSetpoint") == 0)
  local warned = false
  for _, l in ipairs(w.logs) do if l.kind == "warn" then warned = true end end
  check("warned about it", warned)
end

print("\n== 7. Overdue window left by a dead instance is cleaned up ==")
do
  local w = newWorld(liveSetup({
    gvs = {
      AC_AUTOMATIC = "true", AC_RUN_MINUTES = "30", AC_COOLDOWN_MINUTES = "15",
      AC_MIN_RUN_MINUTES = "10", AC_SETPOINT = "22", AC_START_TEMP = "26",
      AC_UNTIL = tostring(1785500000 - 60),   -- deadline already past
      AC_STARTED_AT = tostring(1785500000 - 1860),
      AC_COOLDOWN_UNTIL = "0",
    },
  }))
  w.run()
  local stops = w.methodCalls("setThermostatMode")
  check("overdue stop issued", #stops == 1 and stops[1].args[1] == "Off")
  check("cooldown armed", tonumber(w.gvs.AC_COOLDOWN_UNTIL or "-1") > 1785500000)
end

print("\n== 8. A re-trigger that kills the instance still leaves someone watching ==")
do
  local w = newWorld(liveSetup())
  w.run()                                   -- 12:16:32 start
  w.advance(41); w.retrigger()              -- 12:17:13 trigger kills instance 1
  w.advance(199); w.retrigger()             -- 12:20:32 trigger kills instance 2
  check("still exactly one start", #w.methodCalls("setCoolAndSetpoint") == 1,
        tostring(#w.methodCalls("setCoolAndSetpoint")))
  w.advance(31 * 60)
  local stops = w.methodCalls("setThermostatMode")
  check("the surviving instance stops the A/C", #stops >= 1,
        "no tick loop survived the re-trigger")
  check("stopped close to the deadline",
        stops[1] and stops[1].t - 1785500000 <= 1920,
        stops[1] and tostring(stops[1].t - 1785500000) or "never stopped")
  if not stops[1] then w.dump("killed instance") end
end

print("\n== 9. A/C already running manually is left alone, not claimed and cut off ==")
do
  -- Device 110 already reads Cool — someone started the unit by hand (remote,
  -- another scene) before this trigger fired. No window is open (AC_UNTIL is
  -- untouched by a manual start), so without the guard the scene would
  -- re-command the unit and stop it AC_MIN_RUN_MINUTES later — the bug this
  -- test regresses.
  local w = newWorld(liveSetup())
  w.devices[110].thermostatMode = "Cool"
  w.run()
  check("scene did not re-command the unit", #w.methodCalls("setCoolAndSetpoint") == 0)
  check("no window claimed", tonumber(w.gvs.AC_UNTIL or "-1") == 0)
  check("cooldown armed so it isn't re-evaluated every trigger",
        tonumber(w.gvs.AC_COOLDOWN_UNTIL or "0") > 1785500000)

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
  w.retrigger()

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
  w.retrigger()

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
  w.retrigger()
  check("starts normally on the next temperature trigger",
        #w.methodCalls("setCoolAndSetpoint") == 1)
end

print("\n== 17. Door-close trigger (after an instance kill) does not orphan an open window ==")
do
  local w = newWorld(liveSetup())
  w.run()
  check("A/C started", #w.methodCalls("setCoolAndSetpoint") == 1)

  w.advance(5 * 60)
  w.env.sourceTrigger = {type = "device", deviceID = 197}   -- door-device trigger; door reads closed
  w.retrigger()                                              -- HC3 kills the instance and its tick

  check("window still open (not silently dropped)", tonumber(w.gvs.AC_UNTIL or "-1") > 0)
  check("no start decision forced by this entry", #w.methodCalls("setCoolAndSetpoint") == 1)

  w.advance(26 * 60)   -- past the 30-minute deadline
  local stops = w.methodCalls("setThermostatMode")
  check("deadline stop still fires — window was adopted, not orphaned",
        #stops == 1 and stops[1].args[1] == "Off")
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
