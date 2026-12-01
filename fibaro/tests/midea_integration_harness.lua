-- Offline harness for FibaroMideaIntegration.lua — see fibaro/tests/README.md.
--
-- Run from the repo root:  just test-lua      (or: lua fibaro/tests/midea_integration_harness.lua)
-- Point it at another copy: lua fibaro/tests/midea_integration_harness.lua /path/to/quickapp.lua
--
-- Stub section copied nearly verbatim from weather_bridge_harness.lua (the
-- QuickApp/QuickAppChild class runtime, net.HTTPClient, fibaro.setTimeout,
-- child-device creation, the JSON codec, and the check()/pass-fail footer).
-- Two additions were needed beyond that template:
--
--   * QuickApp:updateProperty — the weather bridge only ever calls
--     updateProperty on a *child*; FibaroMideaIntegration.lua also calls it
--     on the top-level QuickApp singleton (the "log" property, e.g. "Config
--     missing" / "Connecting..."). Added a qaProps store + method mirroring
--     QuickAppChild's, logged into the same propUpdates list under id "QA".
--
--   * The deferred-init pattern. onInit does the required-variable check and
--     synchronous self.http = net.HTTPClient() setup inline, but child
--     creation and poll-loop startup happen inside a
--     fibaro.setTimeout(0, function() ... end) ("Deferred child creation
--     outside onInit sandbox"). w.init() only runs onInit itself — it does
--     not drain timers — so every test that needs children or a poll to have
--     happened calls w.advance(0) immediately after w.init() to flush that
--     zero-delay continuation. Tests that only exercise an action handler's
--     outgoing HTTP command deliberately skip that advance(0): it isolates
--     the single command POST being asserted on from the poll loop's own,
--     unrelated HTTP call.
--
-- Same two simplifications as the weather bridge harness apply here: HTTP
-- responses fire synchronously inside :request(), and json.decode passes
-- Lua tables through untouched (fixtures build the "parsed" body directly)
-- while json.encode/decode still do a real string round-trip for anything
-- that needs one — here, every outgoing command body, since the tests
-- assert on exactly what FibaroMideaIntegration.lua POSTs.

local SCRIPT = arg[1] or "fibaro/FibaroMideaIntegration.lua"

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
    qaProps        = {},              -- top-level QuickApp updateProperty snapshot
    deviceVars     = {},              -- [childId] = {name=value}
    deviceProps    = {},              -- [childId] = {name=value}  (latest snapshot)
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
  -- Added beyond the weather-bridge template: FibaroMideaIntegration.lua calls
  -- self:updateProperty on the top-level QuickApp itself (the "log" field).
  function QuickApp:updateProperty(name, value)
    w.qaProps[name] = value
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

  -- ---- api.* (minimal; extend per-script as needed) ----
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
      print(string.format("  +%5ds HTTP %s %s", c.t - (opts.start_time or 1785500000), tostring(c.options and c.options.method or "GET"), c.url))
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

-- Helper: find a created child's HC3 id by type.
local function childIdByType(w, wantType)
  for _, c in ipairs(w.createdChildren) do
    if c.type == wantType then return c.id end
  end
  return nil
end

print("\n== 1. Missing bridgeUrl/deviceId: aborts before any child, HTTP call, or poll ==")
do
  local w = newWorld({})
  w.init()
  w.advance(0)  -- confirm the deferred continuation was never even scheduled
  check("error logged", w.hasLog("must be set", "error"))
  check("Config missing log property set", w.qaProps.log == "Config missing — set bridgeUrl + deviceId",
    tostring(w.qaProps.log))
  check("no child created", #w.createdChildren == 0)
  check("no HTTP call made", #w.httpCalls == 0)
end

print("\n== 2. First run: deferred timer creates both children and fires one poll ==")
do
  local w = newWorld({
    qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7", pollInterval = "30"},
    http_responder = function(url)
      if url:find("/state", 1, true) then
        return 200, {power = true, mode = 2, indoor_temp = 22.5, target_temp = 24, humidity = 55}
      end
      return 200, {success = true, state = {}}
    end,
  })
  w.init()
  check("nothing created before the deferred timer fires", #w.createdChildren == 0)
  check("no poll before the deferred timer fires", #w.httpCalls == 0)
  check("Connecting log set synchronously in onInit", w.qaProps.log == "Connecting...")

  w.advance(0)  -- flush fibaro.setTimeout(0, ...) — see header note
  check("exactly two children created", #w.createdChildren == 2, tostring(#w.createdChildren))
  check("temp child type", childIdByType(w, "com.fibaro.temperatureSensor") ~= nil)
  check("humidity child type", childIdByType(w, "com.fibaro.humiditySensor") ~= nil)
  check("exactly one poll fired", #w.httpCalls == 1, tostring(#w.httpCalls))
  check("polled the right URL", w.httpCalls[1].url == "http://bridge:8001/devices/7/state")

  local tempId = childIdByType(w, "com.fibaro.temperatureSensor")
  local humId = childIdByType(w, "com.fibaro.humiditySensor")
  check("indoor temp applied", w.deviceProps[tempId].value == 22.5)
  check("setpoint applied", w.deviceProps[tempId].thermostatSetpoint == 24)
  check("humidity applied", w.deviceProps[humId].value == 55)
  if failures > 0 then w.dump("first run") end
end

print("\n== 3. Second run against existing children: creates neither, still polls them ==")
do
  local w = newWorld({
    qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7"},
    existing_children = {
      {id = 501, name = "Midea AC", type = "com.fibaro.temperatureSensor"},
      {id = 502, name = "Midea AC Humidity", type = "com.fibaro.humiditySensor"},
    },
    http_responder = function(url)
      if url:find("/state", 1, true) then
        return 200, {power = true, mode = 2, indoor_temp = 21, humidity = 60}
      end
      return 200, {success = true, state = {}}
    end,
  })
  w.init()
  w.advance(0)
  check("no new child created", #w.createdChildren == 0, tostring(#w.createdChildren))
  check("existing temp child got the poll update", w.deviceProps[501] and w.deviceProps[501].value == 21)
  check("existing humidity child got the poll update", w.deviceProps[502] and w.deviceProps[502].value == 60)
end

print("\n== 4. _applyState mode mapping: Off / Cool / Heat / Dry (opState quirk) ==")
do
  local function pollWorld(state)
    local w = newWorld({
      qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7"},
      http_responder = function(url)
        if url:find("/state", 1, true) then return 200, state end
        return 200, {success = true, state = {}}
      end,
    })
    w.init()
    w.advance(0)
    return w, childIdByType(w, "com.fibaro.temperatureSensor")
  end

  local w1, id1 = pollWorld({power = false})
  check("power=false -> thermostatMode Off", w1.deviceProps[id1].thermostatMode == "Off")
  check("power=false -> opState idle", w1.deviceProps[id1].thermostatOperatingState == "idle")

  local w2, id2 = pollWorld({power = true, mode = 2})
  check("power=true mode=2 -> thermostatMode Cool", w2.deviceProps[id2].thermostatMode == "Cool")
  check("power=true mode=2 -> opState cooling", w2.deviceProps[id2].thermostatOperatingState == "cooling")

  local w3, id3 = pollWorld({power = true, mode = 4})
  check("power=true mode=4 -> thermostatMode Heat", w3.deviceProps[id3].thermostatMode == "Heat")
  check("power=true mode=4 -> opState heating (the one case not power-derived)",
    w3.deviceProps[id3].thermostatOperatingState == "heating")

  -- Not asked for explicitly, but worth pinning down: opState only special-cases
  -- Heat. Any other powered-on mode (Dry here) still reports "cooling".
  local w4, id4 = pollWorld({power = true, mode = 3})
  check("power=true mode=3 (Dry) -> thermostatMode Dry", w4.deviceProps[id4].thermostatMode == "Dry")
  check("quirk: Dry still reports opState=cooling, not a dedicated state",
    w4.deviceProps[id4].thermostatOperatingState == "cooling")
end

print("\n== 5. Fan-speed bucketing, incl. the 102=auto special case ==")
do
  local current = {power = true, mode = 2, indoor_temp = 22}
  local w = newWorld({
    qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7", pollInterval = "10"},
    http_responder = function(url)
      if url:find("/state", 1, true) then return 200, current end
      return 200, {success = true, state = {}}
    end,
  })
  w.init()
  w.advance(0)
  local tempId = childIdByType(w, "com.fibaro.temperatureSensor")

  local function fanCheck(speed, expected, label)
    current.fan_speed = speed
    w.advance(10)
    check(label, w.deviceProps[tempId].thermostatFanMode == expected,
      tostring(w.deviceProps[tempId].thermostatFanMode))
  end

  fanCheck(nil, "auto", "no fan_speed field -> auto")
  fanCheck(40, "low", "fan_speed 40 -> low (<=40 boundary)")
  fanCheck(41, "medium", "fan_speed 41 -> medium (just above low boundary)")
  fanCheck(60, "medium", "fan_speed 60 -> medium (<=60 boundary)")
  fanCheck(61, "high", "fan_speed 61 -> high (just above medium boundary)")
  fanCheck(102, "auto", "fan_speed 102 -> auto (special-cased, not bucketed)")
end

print("\n== 6. setCoolAndSetpoint rejects a non-numeric value ==")
do
  local w = newWorld({
    qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7"},
  })
  w.init()  -- no advance(0): isolate this action's HTTP call from the poll loop

  w.QuickApp:setCoolAndSetpoint("banana")
  check("warns on invalid value", w.hasLog("invalid value", "warn"))
  check("no HTTP call sent", #w.httpCalls == 0, tostring(#w.httpCalls))
end

print("\n== 7. setCoolAndSetpoint(24) sends exactly one POST with power+mode+target_temp ==")
do
  local w = newWorld({
    qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7"},
    http_responder = function(url)
      return 200, {success = true, state = {power = true, mode = 2, target_temp = 24}}
    end,
  })
  w.init()

  w.QuickApp:setCoolAndSetpoint(24)
  check("exactly one HTTP call (single-POST, avoids the two-POST race)", #w.httpCalls == 1, tostring(#w.httpCalls))
  check("POSTed to the command endpoint", w.httpCalls[1].url == "http://bridge:8001/devices/7/command")
  local decoded = json.decode(w.httpCalls[1].options.data)
  check("power=true", decoded.power == true)
  check("mode=2 (Cool)", decoded.mode == 2, tostring(decoded.mode))
  check("target_temp=24", decoded.target_temp == 24, tostring(decoded.target_temp))
end

print("\n== 8. setThermostatMode: Off sends power=false with no mode key; unknown mode is rejected ==")
do
  local w = newWorld({
    qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7"},
    http_responder = function(url) return 200, {success = true, state = {power = false}} end,
  })
  w.init()

  w.QuickApp:setThermostatMode("Off")
  check("one HTTP call for Off", #w.httpCalls == 1, tostring(#w.httpCalls))
  local decoded = json.decode(w.httpCalls[1].options.data)
  check("power=false sent", decoded.power == false)
  check("no mode key sent for Off", decoded.mode == nil)

  w.QuickApp:setThermostatMode("Blizzard")
  check("unknown mode does not add an HTTP call", #w.httpCalls == 1, tostring(#w.httpCalls))
  check("warns on unknown thermostat mode", w.hasLog("Unknown thermostat mode", "warn"))
end

print("\n== 9. setSwingMode / setThermostatFanMode reject unknown names; startVentilation merely ignores a bad speed ==")
do
  -- Note: the task brief groups all three as "reject with a warning and no
  -- HTTP call" for unknown names, but that's only true for setSwingMode and
  -- setThermostatFanMode. Reading _sendCommand's call site inside
  -- startVentilation: an unrecognized speed only skips setting cmd.fan_speed
  -- and warns — cmd = {power=true, mode=5} is still sent unconditionally.
  -- Tests below assert the actual (asymmetric) behavior.
  local w = newWorld({
    qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7"},
    http_responder = function(url) return 200, {success = true, state = {power = true, mode = 5}} end,
  })
  w.init()

  w.QuickApp:setSwingMode("Diagonal")
  check("unknown swing mode warns", w.hasLog("Unknown swing mode", "warn"))
  check("unknown swing mode sends nothing", #w.httpCalls == 0, tostring(#w.httpCalls))

  w.QuickApp:setThermostatFanMode("turbo")
  check("unknown fan mode warns", w.hasLog("Unknown fan mode", "warn"))
  check("unknown fan mode sends nothing", #w.httpCalls == 0, tostring(#w.httpCalls))

  w.QuickApp:startVentilation("ludicrous")
  check("unknown ventilation speed warns", w.hasLog("Unknown ventilation speed", "warn"))
  check("but ventilation command is still sent (speed ignored, not rejected)",
    #w.httpCalls == 1, tostring(#w.httpCalls))
  local decoded1 = json.decode(w.httpCalls[1].options.data)
  check("rejected speed leaves fan_speed unset", decoded1.fan_speed == nil)
  check("power=true still sent", decoded1.power == true)
  check("mode=5 still sent", decoded1.mode == 5)

  w.QuickApp:startVentilation(nil)
  check("startVentilation(nil) sends a command too", #w.httpCalls == 2, tostring(#w.httpCalls))
  local decoded2 = json.decode(w.httpCalls[2].options.data)
  check("no-speed ventilation: power=true", decoded2.power == true)
  check("no-speed ventilation: mode=5", decoded2.mode == 5)
  check("no-speed ventilation: no fan_speed key", decoded2.fan_speed == nil)
end

print("\n== 10. Command response success=false: warns, does not call _applyState ==")
do
  local initialState = {power = true, mode = 2, indoor_temp = 21, target_temp = 23}
  local w = newWorld({
    qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7", pollInterval = "999"},
    http_responder = function(url)
      if url:find("/command", 1, true) then
        return 200, {success = false, error = "unit offline"}
      end
      return 200, initialState
    end,
  })
  w.init()
  w.advance(0)
  local tempId = childIdByType(w, "com.fibaro.temperatureSensor")
  local beforeValue = w.deviceProps[tempId].value
  local beforeMode = w.deviceProps[tempId].thermostatMode
  check("sanity: initial poll applied Cool state", beforeMode == "Cool", tostring(beforeMode))

  w.QuickApp:setThermostatMode("Heat")
  check("command failure is logged as a warning", w.hasLog("Command failed", "warn"))
  check("temp value unchanged after a failed command", w.deviceProps[tempId].value == beforeValue)
  check("temp mode unchanged after a failed command (state.mode=4 never applied)",
    w.deviceProps[tempId].thermostatMode == beforeMode, tostring(w.deviceProps[tempId].thermostatMode))
end

print("\n== 11. setCoolingThermostatSetpoint / setHeatingThermostatSetpoint alias setThermostatSetpoint ==")
do
  local w = newWorld({
    qa_vars = {bridgeUrl = "http://bridge:8001", deviceId = "7"},
    http_responder = function(url) return 200, {success = true, state = {target_temp = 20}} end,
  })
  w.init()

  w.QuickApp:setCoolingThermostatSetpoint(19)
  check("cooling alias sends one command", #w.httpCalls == 1, tostring(#w.httpCalls))
  local d1 = json.decode(w.httpCalls[1].options.data)
  check("cooling alias forwards target_temp=19", d1.target_temp == 19)

  w.QuickApp:setHeatingThermostatSetpoint(26)
  check("heating alias sends a second command", #w.httpCalls == 2, tostring(#w.httpCalls))
  local d2 = json.decode(w.httpCalls[2].options.data)
  check("heating alias forwards target_temp=26", d2.target_temp == 26)
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
