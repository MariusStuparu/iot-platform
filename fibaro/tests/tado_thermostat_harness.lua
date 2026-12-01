-- Offline harness for FibaroTadoThermostatIntegration.lua — see fibaro/tests/README.md.
--
-- Run from the repo root:  just test-lua      (or: lua fibaro/tests/tado_thermostat_harness.lua)
-- Point it at another copy: lua fibaro/tests/tado_thermostat_harness.lua /path/to/quickapp.lua
--
-- This is a sibling of weather_bridge_harness.lua and copies its HC3 stub
-- verbatim (class/QuickApp/QuickAppChild runtime, net.HTTPClient, the
-- virtual clock, initChildDevices/createChildDevice, the check() footer).
-- See that file's header for the two deliberate simplifications versus the
-- real hub (synchronous HTTP responses, json.decode table passthrough) —
-- both apply here unchanged.
--
-- One addition beyond that template: QuickApp:updateProperty(). The weather
-- bridge only ever calls updateProperty on *child* devices, so the shared
-- stub never needed it on the top-level QuickApp singleton. This script
-- mirrors state onto the parent tile (thermostatSetpoint / log / etc. on
-- QuickApp itself), so this harness adds that method, logging into
-- w.deviceProps["QA"] — the same "QA" id already used for top-level log
-- lines in the shared stub.
--
-- Deferred-processing note (see FibaroTadoThermostatIntegration.lua's own
-- comment at the fibaro.setTimeout(0, ...) call in _discoverThermostats):
-- onInit -> startOperationLoop -> _discoverThermostats runs synchronously,
-- so the *first* HTTP request fires immediately inside w.init(). But the
-- response handler defers child creation + starting the poll loop via a
-- zero-delay fibaro.setTimeout, to escape the HTTP callback sandbox. Call
-- w.advance(0) once after w.init() to flush that continuation before
-- asserting on created children or the poll loop having started. The
-- zero-thermostats retry path and the existing-children fast path do NOT
-- go through this deferred hop (see tests 2 and 5 below).

local SCRIPT = arg[1] or "fibaro/FibaroTadoThermostatIntegration.lua"

-- ---- minimal JSON codec (encode is real; decode passes tables through) ----
local json = {}

function json.encode(v)
  local t = type(v)
  if t == "string" then
    return '"' .. v:gsub('[%c"\\]', function(c) return string.format("\\u%04x", c:byte()) end) .. '"'
  elseif t == "number" or t == "boolean" then
    return tostring(v)
  elseif v == nil then
    return "null"
  elseif t == "table" then
    local isArray = #v > 0
    local parts = {}
    if isArray then
      for _, item in ipairs(v) do parts[#parts + 1] = json.encode(item) end
      return "[" .. table.concat(parts, ",") .. "]"
    end
    for k, val in pairs(v) do
      parts[#parts + 1] = json.encode(tostring(k)) .. ":" .. json.encode(val)
    end
    return "{" .. table.concat(parts, ",") .. "}"
  end
  error("json.encode: cannot encode a " .. t)
end

local decodeValue
local function skipWs(s, i) while i <= #s and s:sub(i, i):match("%s") do i = i + 1 end return i end
local function decodeString(s, i)
  i = i + 1
  local out = {}
  while s:sub(i, i) ~= '"' do
    local c = s:sub(i, i)
    if c == "\\" then i = i + 1; out[#out + 1] = s:sub(i, i) else out[#out + 1] = c end
    i = i + 1
  end
  return table.concat(out), i + 1
end
decodeValue = function(s, i)
  i = skipWs(s, i)
  local c = s:sub(i, i)
  if c == '"' then return decodeString(s, i)
  elseif c == "{" then
    local t = {}
    i = skipWs(s, i + 1)
    if s:sub(i, i) == "}" then return t, i + 1 end
    while true do
      local k; k, i = decodeString(s, skipWs(s, i))
      i = skipWs(s, i) + 1
      local v; v, i = decodeValue(s, i)
      t[k] = v
      i = skipWs(s, i)
      if s:sub(i, i) == "," then i = i + 1 else break end
    end
    return t, skipWs(s, i) + 1
  elseif c == "[" then
    local t = {}
    i = skipWs(s, i + 1)
    if s:sub(i, i) == "]" then return t, i + 1 end
    while true do
      local v; v, i = decodeValue(s, i)
      t[#t + 1] = v
      i = skipWs(s, i)
      if s:sub(i, i) == "," then i = i + 1 else break end
    end
    return t, skipWs(s, i) + 1
  elseif s:sub(i, i + 3) == "true" then return true, i + 4
  elseif s:sub(i, i + 4) == "false" then return false, i + 5
  elseif s:sub(i, i + 3) == "null" then return nil, i + 4
  else
    local numStr = s:match("^%-?%d+%.?%d*[eE]?[%+%-]?%d*", i)
    return tonumber(numStr), i + #numStr
  end
end
function json.decode(s)
  if type(s) == "table" then return s end   -- harness fixture shortcut, see header
  return (decodeValue(s, 1))
end

-- ---------------------------------------------------------------------------

local function newWorld(opts)
  opts = opts or {}
  local w = {
    clock          = opts.start_time or 1785500000,
    timers         = {},              -- {at=, fn=}
    logs           = {},
    qaVars         = opts.qa_vars or {},         -- top-level QuickApp variables
    deviceVars     = opts.device_vars or {},      -- [childId] = {name=value}, pre-seedable
    deviceProps    = {},              -- [childId] = {name=value}  (latest snapshot; "QA" = parent tile)
    propUpdates    = {},              -- ordered log of every updateProperty call
    httpCalls      = {},              -- {url=, options=}
    httpResponder  = opts.http_responder or function() return 503, nil end,
    createdChildren = {},             -- devices created via createChildDevice, in order
    existingChildren = opts.existing_children or {},  -- pre-populated before onInit
    nextChildId    = opts.next_child_id or 200,
    blockCreateChild = opts.block_create_child or false,
  }

  local env = {}
  w.env = env

  -- ---- class() / QuickAppChild ----
  function env.class(name)
    return function(base)
      local cls = {}
      cls.__index = cls
      if base then setmetatable(cls, {__index = base}) end
      env[name] = cls
      return cls
    end
  end

  local QuickAppChild = {}
  QuickAppChild.__index = QuickAppChild
  function QuickAppChild.__init(self, device)
    self.id = device.id
    self.name = device.name
    self.type = device.type
  end
  function QuickAppChild:debug(msg)   table.insert(w.logs, {t = w.clock, kind = "debug", id = self.id, msg = msg}) end
  function QuickAppChild:trace(msg)   table.insert(w.logs, {t = w.clock, kind = "trace", id = self.id, msg = msg}) end
  function QuickAppChild:warning(msg) table.insert(w.logs, {t = w.clock, kind = "warn",  id = self.id, msg = msg}) end
  function QuickAppChild:error(msg)   table.insert(w.logs, {t = w.clock, kind = "error", id = self.id, msg = msg}) end
  function QuickAppChild:getVariable(name)
    return (w.deviceVars[self.id] and w.deviceVars[self.id][name]) or ""
  end
  function QuickAppChild:setVariable(name, value)
    w.deviceVars[self.id] = w.deviceVars[self.id] or {}
    w.deviceVars[self.id][name] = value
  end
  function QuickAppChild:updateProperty(name, value)
    w.deviceProps[self.id] = w.deviceProps[self.id] or {}
    w.deviceProps[self.id][name] = value
    table.insert(w.propUpdates, {t = w.clock, id = self.id, name = name, value = value})
  end
  env.QuickAppChild = QuickAppChild

  -- ---- the QuickApp singleton ("self" at the top level) ----
  local QuickApp = {}
  QuickApp.__index = QuickApp
  QuickApp.childDevices = {}

  function QuickApp:debug(msg)   table.insert(w.logs, {t = w.clock, kind = "debug", id = "QA", msg = msg}) end
  function QuickApp:trace(msg)   table.insert(w.logs, {t = w.clock, kind = "trace", id = "QA", msg = msg}) end
  function QuickApp:warning(msg) table.insert(w.logs, {t = w.clock, kind = "warn",  id = "QA", msg = msg}) end
  function QuickApp:error(msg)   table.insert(w.logs, {t = w.clock, kind = "error", id = "QA", msg = msg}) end
  function QuickApp:getVariable(name) return w.qaVars[name] or "" end
  function QuickApp:setVariable(name, value) w.qaVars[name] = value end

  -- Not present in the weather-bridge template: this script mirrors state onto
  -- the parent QuickApp tile itself (thermostatSetpoint/log/etc.), so the
  -- stub needs updateProperty at the top level too. Logged under id "QA",
  -- same convention as the log helpers above.
  function QuickApp:updateProperty(name, value)
    w.deviceProps["QA"] = w.deviceProps["QA"] or {}
    w.deviceProps["QA"][name] = value
    table.insert(w.propUpdates, {t = w.clock, id = "QA", name = name, value = value})
  end

  function QuickApp:initChildDevices(classMap)
    self.childDevices = self.childDevices or {}
    for _, dev in ipairs(w.existingChildren) do
      local clsRef = classMap[dev.type]
      if clsRef then
        local instance = setmetatable({}, clsRef)
        instance:__init(dev)
        self.childDevices[dev.id] = instance
      end
    end
  end

  function QuickApp:createChildDevice(params, classRef)
    if w.blockCreateChild then error("createChildDevice blocked (simulated HC3 failure)") end
    w.nextChildId = w.nextChildId + 1
    local dev = {id = w.nextChildId, name = params.name, type = params.type, className = params.className}
    local instance = setmetatable({}, classRef)
    instance:__init(dev)
    self.childDevices[dev.id] = instance
    table.insert(w.createdChildren, dev)
    return instance
  end

  env.QuickApp = QuickApp
  w.QuickApp = QuickApp

  -- ---- net.HTTPClient ----
  env.net = {
    HTTPClient = function()
      local client = {}
      function client:request(url, spec)
        table.insert(w.httpCalls, {t = w.clock, url = url, options = spec.options})
        local status, data = w.httpResponder(url, spec.options)
        if status == nil then
          if spec.error then spec.error(data or "connection failed") end
        else
          if spec.success then spec.success({status = status, data = data}) end
        end
      end
      return client
    end,
  }

  -- ---- fibaro.setTimeout / clearTimeout (shared with scene timers) ----
  env.fibaro = {
    setTimeout = function(ms, fn)
      local ref = {at = w.clock + ms / 1000, fn = fn}
      table.insert(w.timers, ref)
      return ref
    end,
    clearTimeout = function(ref)
      for i, t in ipairs(w.timers) do
        if t == ref then table.remove(w.timers, i); return end
      end
    end,
  }

  -- ---- api.* (minimal; unused by this script but kept for stub parity) ----
  env.api = {
    get = function(path) return nil end,
    post = function(path, body) return nil end,
  }

  env.json = json
  env.os = {time = function() return math.floor(w.clock) end, date = os.date}
  env.math, env.string, env.table = math, string, table
  env.tostring, env.tonumber, env.type = tostring, tonumber, type
  env.pcall, env.ipairs, env.pairs = pcall, ipairs, pairs
  env.print, env.error, env.select = print, error, select
  env.setmetatable, env.getmetatable = setmetatable, getmetatable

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

  -- Load + run onInit once. Equivalent to HC3 starting the QuickApp.
  function w.init()
    local chunk, err = loadfile(SCRIPT, "t", env)
    if not chunk then error("load failed: " .. tostring(err)) end
    local ok, rerr = pcall(chunk)
    if not ok then table.insert(w.logs, {t = w.clock, kind = "ERROR", msg = tostring(rerr)}) end
    if QuickApp.onInit then
      local ok2, rerr2 = pcall(QuickApp.onInit, QuickApp)
      if not ok2 then table.insert(w.logs, {t = w.clock, kind = "ERROR", msg = tostring(rerr2)}) end
    end
    return ok
  end

  function w.hasLog(substr, kind)
    for _, l in ipairs(w.logs) do
      if (not kind or l.kind == kind) and l.msg and tostring(l.msg):find(substr, 1, true) then return true end
    end
    return false
  end

  function w.dump(label)
    print("--- " .. label .. " ---")
    for _, l in ipairs(w.logs) do
      print(string.format("  +%5ds [%s/%s] %s", l.t - (opts.start_time or 1785500000), tostring(l.id), l.kind, l.msg))
    end
    for _, u in ipairs(w.propUpdates) do
      print(string.format("  +%5ds PROP %s.%s = %s", u.t - (opts.start_time or 1785500000), tostring(u.id), u.name, tostring(u.value)))
    end
    for _, c in ipairs(w.httpCalls) do
      print(string.format("  +%5ds HTTP %s", c.t - (opts.start_time or 1785500000), c.url))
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

print("\n== 1. Missing tadoLocalUrl variable: aborts before any HTTP call ==")
do
  local w = newWorld({})
  w.init()
  check("error logged", w.hasLog("required", "error"))
  check("no HTTP call made", #w.httpCalls == 0)
  check("no child created", #w.createdChildren == 0)
end

print("\n== 2. Discovery with zero thermostats: retries in 30s, creates nothing ==")
do
  local w = newWorld({
    qa_vars = {tadoLocalUrl = "http://192.168.0.218:4407"},
    http_responder = function(url)
      if url:find("/thermostats", 1, true) then return 200, {thermostats = {}} end
      return 404, nil
    end,
  })
  w.init()
  check("one discovery HTTP call so far", #w.httpCalls == 1, tostring(#w.httpCalls))
  check("no children before retry", #w.createdChildren == 0)
  check("warning logged", w.hasLog("No thermostats found", "warn"))
  w.advance(30)
  check("a second HTTP call fires after 30s", #w.httpCalls == 2, tostring(#w.httpCalls))
  check("still no children after the retry fires", #w.createdChildren == 0)
end

print("\n== 3/4/7. N thermostats -> 3N children, first device_id wins as primary, only primary mirrors onto the parent tile ==")
local thermostats34 = {
  { device_id = 99, zone_name = "Living Room", serial_number = "AA1",
    state = { mode = 1, cur_heating = 1, cur_temp_c = 21.5, hum_perc = 45, target_temp_c = 22.0 } },
  { device_id = 5, zone_name = "Bedroom", serial_number = "BB2",
    state = { mode = 0, cur_heating = 0, cur_temp_c = 18.0, hum_perc = 50, target_temp_c = 18.0 } },
}
local w34 = newWorld({
  qa_vars = {tadoLocalUrl = "http://192.168.0.218:4407", pollInterval = "60"},
  http_responder = function(url)
    if url:find("/thermostats", 1, true) then return 200, {thermostats = thermostats34} end
    return 404, nil
  end,
})
do
  w34.init()
  check("discovery HTTP fired synchronously inside w.init()", #w34.httpCalls == 1, tostring(#w34.httpCalls))
  check("children deferred: none yet before advance(0)", #w34.createdChildren == 0)

  w34.advance(0)  -- flush the fibaro.setTimeout(0, ...) continuation

  check("exactly 3*N children created (N=2)", #w34.createdChildren == 6, tostring(#w34.createdChildren))
  check("poll loop started too (second HTTP call)", #w34.httpCalls == 2, tostring(#w34.httpCalls))

  -- (4) first discovered device_id becomes primary, even though 5 < 99.
  check("primary device is the FIRST in the response (99), not the lowest id",
    w34.QuickApp._primaryDeviceId == 99, tostring(w34.QuickApp._primaryDeviceId))

  -- (3) per-device classification: thermostat/humidity/setpoint present with
  -- correct tadoRole and tadoDeviceId.
  for _, devId in ipairs({99, 5}) do
    local entry = w34.QuickApp.deviceMap[devId]
    check("device " .. devId .. ": thermostat child present", entry and entry.thermostat ~= nil)
    check("device " .. devId .. ": humidity child present", entry and entry.humidity ~= nil)
    check("device " .. devId .. ": setpoint child present", entry and entry.setpoint ~= nil)
    if entry then
      check("device " .. devId .. ": thermostat tadoRole == 'thermostat'",
        w34.deviceVars[entry.thermostat.id].tadoRole == "thermostat")
      check("device " .. devId .. ": setpoint tadoRole == 'setpoint'",
        w34.deviceVars[entry.setpoint.id].tadoRole == "setpoint")
      check("device " .. devId .. ": thermostat tadoDeviceId set",
        w34.deviceVars[entry.thermostat.id].tadoDeviceId == tostring(devId))
      check("device " .. devId .. ": humidity tadoDeviceId set",
        w34.deviceVars[entry.humidity.id].tadoDeviceId == tostring(devId))
      check("device " .. devId .. ": setpoint tadoDeviceId set",
        w34.deviceVars[entry.setpoint.id].tadoDeviceId == tostring(devId))
    end
  end

  -- (7) after the first poll (already fired above via the deferred
  -- _startPollLoop), the parent tile mirrors the PRIMARY device's setpoint.
  check("parent tile mirrors primary device's setpoint after first poll",
    w34.deviceProps.QA and w34.deviceProps.QA.thermostatSetpoint == 22.0,
    tostring(w34.deviceProps.QA and w34.deviceProps.QA.thermostatSetpoint))

  -- Now change ONLY the non-primary device's state and let the next
  -- scheduled poll pick it up. The parent tile must NOT move.
  thermostats34[2].state.target_temp_c = 30.0
  thermostats34[2].state.cur_heating = 1
  local callsBefore = #w34.httpCalls
  w34.advance(60)
  check("a third (scheduled) poll fired", #w34.httpCalls == callsBefore + 1, tostring(#w34.httpCalls))
  check("parent tile UNCHANGED by a non-primary device's poll update",
    w34.deviceProps.QA.thermostatSetpoint == 22.0,
    tostring(w34.deviceProps.QA.thermostatSetpoint))
  local nonPrimaryEntry = w34.QuickApp.deviceMap[5]
  check("non-primary device's OWN setpoint child DID update",
    w34.deviceProps[nonPrimaryEntry.setpoint.id].value == 30.0,
    tostring(w34.deviceProps[nonPrimaryEntry.setpoint.id].value))

  if failures > 0 then w34.dump("3/4/7 combined") end
end

print("\n== 5. Pre-existing children, no new devices: discovery still runs, creates no duplicates ==")
do
  local w = newWorld({
    qa_vars = {tadoLocalUrl = "http://192.168.0.218:4407", pollInterval = "60"},
    existing_children = {
      {id = 501, name = "Living Room", type = "com.fibaro.temperatureSensor"},
      {id = 502, name = "Living Room Humidity", type = "com.fibaro.humiditySensor"},
      {id = 503, name = "Living Room Setpoint", type = "com.fibaro.temperatureSensor"},
    },
    device_vars = {
      [501] = {tadoDeviceId = "10", tadoRole = "thermostat"},
      [502] = {tadoDeviceId = "10"},
      [503] = {tadoDeviceId = "10", tadoRole = "setpoint"},
    },
    http_responder = function(url)
      if url:find("/thermostats", 1, true) then
        return 200, {thermostats = {
          { device_id = 10, zone_name = "Living Room", serial_number = "AA1",
            state = { mode = 1, cur_heating = 1, cur_temp_c = 20.0, hum_perc = 40, target_temp_c = 21.0 } },
        }}
      end
      return 404, nil
    end,
  })
  w.init()

  check("discovery HTTP call fires even with pre-existing children",
    #w.httpCalls == 1, tostring(#w.httpCalls))
  check("no children created before the deferred continuation flushes",
    #w.createdChildren == 0)

  w.advance(0)  -- flush the fibaro.setTimeout(0, ...) continuation, as in test 3/4/7

  check("still no NEW children were created (idempotent re-discovery)",
    #w.createdChildren == 0, tostring(#w.createdChildren))
  check("poll loop started too (second HTTP call)", #w.httpCalls == 2, tostring(#w.httpCalls))

  local entry = w.QuickApp.deviceMap[10]
  check("deviceMap classified device 10", entry ~= nil)
  if entry then
    check("thermostat child correctly identified by tadoRole", entry.thermostat and entry.thermostat.id == 501)
    check("humidity child correctly identified by type", entry.humidity and entry.humidity.id == 502)
    check("setpoint child correctly identified by tadoRole", entry.setpoint and entry.setpoint.id == 503)
  end
  check("primary device recovered from existing children", w.QuickApp._primaryDeviceId == 10,
    tostring(w.QuickApp._primaryDeviceId))
  check("poll applied state to the pre-existing thermostat child",
    w.deviceProps[501] and w.deviceProps[501].thermostatSetpoint == 21.0,
    tostring(w.deviceProps[501] and w.deviceProps[501].thermostatSetpoint))
end

print("\n== 5b. Pre-existing children + a newly-added device in the SAME discovery response ==")
do
  local w = newWorld({
    qa_vars = {tadoLocalUrl = "http://192.168.0.218:4407", pollInterval = "60"},
    existing_children = {
      {id = 501, name = "Living Room", type = "com.fibaro.temperatureSensor"},
      {id = 502, name = "Living Room Humidity", type = "com.fibaro.humiditySensor"},
      {id = 503, name = "Living Room Setpoint", type = "com.fibaro.temperatureSensor"},
    },
    device_vars = {
      [501] = {tadoDeviceId = "10", tadoRole = "thermostat"},
      [502] = {tadoDeviceId = "10"},
      [503] = {tadoDeviceId = "10", tadoRole = "setpoint"},
    },
    http_responder = function(url)
      if url:find("/thermostats", 1, true) then
        return 200, {thermostats = {
          { device_id = 10, zone_name = "Living Room", serial_number = "AA1",
            state = { mode = 1, cur_heating = 1, cur_temp_c = 20.0, hum_perc = 40, target_temp_c = 21.0 } },
          -- Newly paired in the Tado app after device 10 already had HC3 children.
          { device_id = 11, zone_name = "Radiator", serial_number = "VA123",
            state = { mode = 1, cur_heating = 1, cur_temp_c = 19.0, hum_perc = 42, target_temp_c = 20.5 } },
        }}
      end
      return 404, nil
    end,
  })
  w.init()
  w.advance(0)

  check("exactly 3 new children created (only for device 11)",
    #w.createdChildren == 3, tostring(#w.createdChildren))

  local existing = w.QuickApp.deviceMap[10]
  check("device 10 reused its existing children, not duplicated",
    existing and existing.thermostat.id == 501 and existing.humidity.id == 502
      and existing.setpoint.id == 503)

  local fresh = w.QuickApp.deviceMap[11]
  check("device 11 got a fresh thermostat/humidity/setpoint child set",
    fresh and fresh.thermostat and fresh.humidity and fresh.setpoint)
  if fresh then
    check("device 11 thermostat tadoDeviceId set",
      w.deviceVars[fresh.thermostat.id].tadoDeviceId == "11")
  end
  check("primary device stays 10 (first ever discovered, unaffected by later additions)",
    w.QuickApp._primaryDeviceId == 10, tostring(w.QuickApp._primaryDeviceId))
end

print("\n== 6. _processDeviceState mode/operating-state mapping ==")
do
  local w = newWorld({
    qa_vars = {tadoLocalUrl = "http://192.168.0.218:4407", pollInterval = "999"},
    http_responder = function(url)
      if url:find("/thermostats", 1, true) then
        return 200, {thermostats = {
          { device_id = 1, zone_name = "Office", serial_number = "ZZ1",
            state = { mode = 1, cur_heating = 0, cur_temp_c = 19.0, hum_perc = 40, target_temp_c = 20.0 } },
        }}
      end
      return 404, nil
    end,
  })
  w.init()
  w.advance(0)
  local child = w.QuickApp.deviceMap[1].thermostat

  w.QuickApp:_processDeviceState(1, { mode = 0, cur_heating = 0, cur_temp_c = 19.0, target_temp_c = 20.0 })
  check("mode 0 -> 'Off'", w.deviceProps[child.id].thermostatMode == "Off",
    tostring(w.deviceProps[child.id].thermostatMode))
  check("cur_heating 0 -> operating state 'idle'", w.deviceProps[child.id].thermostatOperatingState == "idle",
    tostring(w.deviceProps[child.id].thermostatOperatingState))

  w.QuickApp:_processDeviceState(1, { mode = 1, cur_heating = 1, cur_temp_c = 19.0, target_temp_c = 20.0 })
  check("mode 1 (non-zero) -> 'Heat'", w.deviceProps[child.id].thermostatMode == "Heat",
    tostring(w.deviceProps[child.id].thermostatMode))
  check("cur_heating 1 -> operating state 'heating'", w.deviceProps[child.id].thermostatOperatingState == "heating",
    tostring(w.deviceProps[child.id].thermostatOperatingState))
end

print("\n== 8. setThermostatSetpoint edge cases and happy path ==")
do
  print("  -- 8a. non-numeric value: warns, sends nothing --")
  local w = newWorld({
    qa_vars = {tadoLocalUrl = "http://192.168.0.218:4407"},
    http_responder = function(url)
      if url:find("/thermostats", 1, true) then return 200, {thermostats = {}} end
      return 404, nil
    end,
  })
  w.init()
  local callsBefore = #w.httpCalls
  w.QuickApp:setThermostatSetpoint("not-a-number")
  check("invalid-value warning logged", w.hasLog("invalid value", "warn"))
  check("no HTTP call sent", #w.httpCalls == callsBefore)
end

do
  print("  -- 8b. no primary device discovered yet: warns, sends nothing --")
  local w = newWorld({
    qa_vars = {tadoLocalUrl = "http://192.168.0.218:4407"},
    http_responder = function(url)
      if url:find("/thermostats", 1, true) then return 200, {thermostats = {}} end
      return 404, nil
    end,
  })
  w.init()  -- zero-thermostat discovery: _primaryDeviceId never gets set
  check("primary is nil before any successful discovery", w.QuickApp._primaryDeviceId == nil)
  local callsBefore = #w.httpCalls
  w.QuickApp:setThermostatSetpoint(21)
  check("'no primary device' warning logged", w.hasLog("no primary device discovered yet", "warn"))
  check("no HTTP call sent", #w.httpCalls == callsBefore)
end

do
  print("  -- 8c/8d. normal call builds the URL, updates the tile, schedules a re-poll; alias delegates --")
  local thermostats8 = {
    { device_id = 77, zone_name = "Kitchen", serial_number = "KK1",
      state = { mode = 1, cur_heating = 1, cur_temp_c = 20.0, hum_perc = 40, target_temp_c = 20.0 } },
  }
  local w = newWorld({
    qa_vars = {tadoLocalUrl = "http://192.168.0.218:4407", pollInterval = "999"},
    http_responder = function(url)
      if url:find("/set%?temperature=") then return 200, nil end
      if url:find("/thermostats", 1, true) then return 200, {thermostats = thermostats8} end
      return 404, nil
    end,
  })
  w.init()
  w.advance(0)
  check("primary established", w.QuickApp._primaryDeviceId == 77)

  local callsBefore = #w.httpCalls
  w.QuickApp:setThermostatSetpoint(23.5)
  local lastCall = w.httpCalls[#w.httpCalls]
  check("a POST fired", #w.httpCalls == callsBefore + 1, tostring(#w.httpCalls))
  check("URL targets the primary device with temperature in the query string",
    lastCall.url == "http://192.168.0.218:4407/thermostats/77/set?temperature=23.5",
    tostring(lastCall.url))
  check("POST method used", lastCall.options and lastCall.options.method == "POST")
  check("parent tile updated immediately on 200",
    w.deviceProps.QA.thermostatSetpoint == 23.5 and w.deviceProps.QA.heatingThermostatSetpoint == 23.5)

  local callsBeforePoll = #w.httpCalls
  w.advance(3)  -- confirmation re-poll scheduled 3s out
  check("confirmation re-poll fired 3s later", #w.httpCalls == callsBeforePoll + 1, tostring(#w.httpCalls))

  print("  -- 8d. setHeatingThermostatSetpoint is an alias --")
  local callsBeforeAlias = #w.httpCalls
  w.QuickApp:setHeatingThermostatSetpoint(24)
  local aliasCall = w.httpCalls[#w.httpCalls]
  check("alias produced its own POST", #w.httpCalls == callsBeforeAlias + 1)
  check("alias URL matches the non-alias code path",
    aliasCall.url == "http://192.168.0.218:4407/thermostats/77/set?temperature=24",
    tostring(aliasCall.url))
  check("alias updates the tile the same way", w.deviceProps.QA.thermostatSetpoint == 24)
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
