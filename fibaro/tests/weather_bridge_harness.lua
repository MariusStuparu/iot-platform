-- Offline harness for FibaroWeatherBridge.lua — see fibaro/tests/README.md.
--
-- Run from the repo root:  just test-lua      (or: lua fibaro/tests/weather_bridge_harness.lua)
-- Point it at another copy: lua fibaro/tests/weather_bridge_harness.lua /path/to/quickapp.lua
--
-- This is the one-poll-loop / one-HTTP-GET QuickApp shape used across the
-- Weather Bridge family: WeatherBridge fans a single flat HTTP payload out
-- across ~18 child devices (SENSOR_DEFS). The stub section below sets up the
-- usual class()/QuickAppChild/net.HTTPClient/timer plumbing every QuickApp
-- harness in this directory needs, then the tests below exercise the
-- fan-out behaviour that is unique to this script: per-field convert
-- functions, logLabels formatting, and a missing field leaving its child
-- untouched.
--
-- Two deliberate simplifications versus the real hub, both harmless for the
-- logic under test:
--   * net.HTTPClient responses fire synchronously inside :request() — nothing
--     here has a code path that depends on a response racing a timer.
--   * json.decode is a passthrough when handed a table: test fixtures build
--     the "parsed" response body directly instead of round-tripping through
--     real JSON text, since the script never inspects raw wire bytes.
--     json.encode/decode still do a real string round-trip for anything that
--     legitimately needs one (nothing here does, but the codec is kept
--     identical to the other harnesses for consistency).

local SCRIPT = arg[1] or "fibaro/FibaroWeatherBridge.lua"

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
      print(string.format("  +%5ds HTTP GET %s", c.t - (opts.start_time or 1785500000), c.url))
    end
  end

  return w
end

-- ============================================================
-- FIXTURES — mirrors FibaroWeatherBridge.lua's SENSOR_DEFS
-- ============================================================

-- Same constants the script uses (kept independent here on purpose: we are
-- computing the *expected* output, not importing the implementation).
local function kpaToMmhg(v) return v * 7.50062 end
local function boolToNum(v) return (v == true or v == "true") and 1 or 0 end

-- One entry per SENSOR_DEFS key, in script order, so test 2 can assert
-- creation order and test 6 can name a specific sensor to fail.
local SENSOR_KEYS = {
  "temperature", "humidity", "illuminance", "pressure", "wind_speed",
  "wind_direction", "uv_index", "gust_speed", "precipitation", "dew_point",
  "wind_chill", "humidex", "apparent_temperature", "heat_stress", "rain_rate",
  "pressure_trend", "rain_status", "rain_intensity",
}

local SENSOR_NAMES = {
  temperature = "WS90 Temperature", humidity = "WS90 Humidity",
  illuminance = "WS90 Luminosity", pressure = "WS90 Pressure",
  wind_speed = "WS90 Wind Speed", wind_direction = "WS90 Wind Direction",
  uv_index = "WS90 UV Index", gust_speed = "WS90 Gust Speed",
  precipitation = "WS90 Precipitation", dew_point = "WS90 Dew Point",
  wind_chill = "WS90 Wind Chill", humidex = "WS90 Humidex",
  apparent_temperature = "WS90 Apparent Temp", heat_stress = "WS90 Heat Stress",
  rain_rate = "WS90 Rain Rate", pressure_trend = "WS90 Pressure Trend",
  rain_status = "WS90 Rain Status", rain_intensity = "WS90 Rain Intensity",
}

-- A full WS90 payload, one value per sensor, plus the required status field.
local function fullPayload(overrides)
  local p = {
    status = "ok",
    temperature = 21.5, humidity = 55, illuminance = 12000, pressure = 101.3,
    wind_speed = 3.2, wind_direction = 180, uv_index = 4, gust_speed = 5.1,
    precipitation = 0.0, dew_point = 12.3, wind_chill = 20.1, humidex = 23.4,
    apparent_temperature = 21.0, heat_stress = 10, rain_rate = 0.0,
    pressure_trend = 0.05, rain_status = true, rain_intensity = 1,
  }
  if overrides then for k, v in pairs(overrides) do p[k] = v end end
  return p
end

-- Expected {value, unit, log} for the fullPayload() defaults above, keyed by
-- sensor key. Mirrors each SENSOR_DEFS entry's unit/format/convert/logLabels.
local EXPECT_FULL = {
  temperature           = {value = 21.5,               unit = "°C",     log = "21.5°C"},
  humidity              = {value = 55,                 unit = "%",      log = "55%"},
  illuminance           = {value = 12000,               unit = "lux",    log = "12000 lux"},
  pressure              = {value = kpaToMmhg(101.3),    unit = "mmHg",   log = string.format("%.1f mmHg", kpaToMmhg(101.3))},
  wind_speed            = {value = 3.2,                 unit = "m/s",    log = "3.2 m/s"},
  wind_direction        = {value = 180,                 unit = "°",      log = "180°"},
  uv_index              = {value = 4,                   unit = "UV",     log = "4"},
  gust_speed            = {value = 5.1,                 unit = "m/s",    log = "5.1 m/s"},
  precipitation         = {value = 0.0,                 unit = "mm",     log = "0.0 mm"},
  dew_point             = {value = 12.3,                unit = "°C",     log = "12.3°C"},
  wind_chill            = {value = 20.1,                unit = "°C",     log = "20.1°C"},
  humidex               = {value = 23.4,                unit = "°C",     log = "23.4°C"},
  apparent_temperature  = {value = 21.0,                unit = "°C",     log = "21.0°C"},
  heat_stress           = {value = 10,                  unit = "%",      log = "10%"},
  rain_rate             = {value = 0.0,                 unit = "mm/h",   log = "0.0 mm/h"},
  pressure_trend        = {value = kpaToMmhg(0.05),     unit = "mmHg/h", log = string.format("%.2f mmHg/h", kpaToMmhg(0.05))},
  rain_status            = {value = boolToNum(true),     unit = "",       log = "1"},
  rain_intensity         = {value = 1,                   unit = "",       log = "Low"},  -- logLabels[1+1]
}

local function almostEqual(a, b)
  if type(a) ~= "number" or type(b) ~= "number" then return a == b end
  return math.abs(a - b) < 1e-9
end

-- Maps sensorKey -> childId for a world that has already run onInit, using
-- the sensorKey variable the script itself sets on each created child.
local function keyToId(w)
  local map = {}
  for _, c in ipairs(w.createdChildren) do
    local vars = w.deviceVars[c.id]
    if vars and vars.sensorKey and vars.sensorKey ~= "" then
      map[vars.sensorKey] = c.id
    end
  end
  return map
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

print("\n== 1. Missing weathrBridgeUrl variable: no child created, no poll started ==")
do
  local w = newWorld({})
  w.init()
  check("error logged", w.hasLog("required", "error"))
  check("no child created", #w.createdChildren == 0)
  check("no HTTP call made", #w.httpCalls == 0)
end

print("\n== 2. First run creates all 18 children; a restart reuses them (no duplicates) ==")
do
  local wA = newWorld({
    qa_vars = {weathrBridgeUrl = "http://weather-bridge:8090", pollInterval = "30"},
    http_responder = function(url) return 200, fullPayload() end,
  })
  wA.init()
  check("18 children created", #wA.createdChildren == 18, tostring(#wA.createdChildren))
  local allMultilevel = true
  for _, c in ipairs(wA.createdChildren) do
    if c.type ~= "com.fibaro.multilevelSensor" then allMultilevel = false end
  end
  check("all children are com.fibaro.multilevelSensor", allMultilevel)
  check("creation order matches SENSOR_DEFS order", wA.createdChildren[1].name == SENSOR_NAMES[SENSOR_KEYS[1]]
    and wA.createdChildren[18].name == SENSOR_NAMES[SENSOR_KEYS[18]])
  check("one poll fired on init", #wA.httpCalls == 1, tostring(#wA.httpCalls))
  check("polled the right URL", wA.httpCalls[1] and wA.httpCalls[1].url == "http://weather-bridge:8090/api/weather/latest")

  local idsA = keyToId(wA)
  for _, key in ipairs(SENSOR_KEYS) do
    check("sensorUnit variable set for " .. key, wA.deviceVars[idsA[key]] and wA.deviceVars[idsA[key]].sensorUnit == EXPECT_FULL[key].unit)
  end
  if failures > 0 then wA.dump("first run") end

  -- Simulate an HC3 restart: same children persist with their variables.
  local existing = {}
  for _, c in ipairs(wA.createdChildren) do
    existing[#existing + 1] = {id = c.id, name = c.name, type = c.type}
  end
  local wB = newWorld({
    qa_vars = {weathrBridgeUrl = "http://weather-bridge:8090"},
    existing_children = existing,
    http_responder = function() return 200, fullPayload({temperature = 99.9}) end,
  })
  for key, id in pairs(idsA) do
    wB.deviceVars[id] = {sensorKey = key, sensorUnit = EXPECT_FULL[key].unit}
  end
  wB.init()
  check("no new child created on restart", #wB.createdChildren == 0, tostring(#wB.createdChildren))
  -- keyToId() only knows about *newly* created children; reused children keep
  -- their original ids from idsA, which we fed into wB.deviceVars above.
  local tempId = idsA.temperature
  check("reused child still receives updates", wB.deviceProps[tempId] and almostEqual(wB.deviceProps[tempId].value, 99.9),
    tostring(wB.deviceProps[tempId] and wB.deviceProps[tempId].value))
end

print("\n== 3. A poll response updates every sensor (value/unit/log), incl. convert + logLabels ==")
do
  local w = newWorld({
    qa_vars = {weathrBridgeUrl = "http://weather-bridge:8090", pollInterval = "30"},
    http_responder = function() return 200, fullPayload() end,
  })
  w.init()
  local ids = keyToId(w)
  for _, key in ipairs(SENSOR_KEYS) do
    local id = ids[key]
    local exp = EXPECT_FULL[key]
    local props = id and w.deviceProps[id]
    check(key .. " value", props and almostEqual(props.value, exp.value),
      props and tostring(props.value) or "no props")
    check(key .. " unit", props and props.unit == exp.unit,
      props and tostring(props.unit) or "no props")
    check(key .. " log", props and props.log == exp.log,
      props and tostring(props.log) or "no props")
  end
  if failures > 0 then w.dump("full poll") end
end

print("\n== 4. A field absent from the response leaves that child's properties untouched ==")
do
  local pollNum = 0
  local w = newWorld({
    qa_vars = {weathrBridgeUrl = "http://weather-bridge:8090", pollInterval = "10"},
    http_responder = function()
      pollNum = pollNum + 1
      if pollNum == 1 then
        return 200, fullPayload()
      end
      -- second poll: humidity is missing entirely, temperature changes
      local p = fullPayload({temperature = 30.0})
      p.humidity = nil
      return 200, p
    end,
  })
  w.init()
  local ids = keyToId(w)
  check("humidity baseline set on first poll", w.deviceProps[ids.humidity].value == 55)

  w.advance(10)
  check("second poll fired", #w.httpCalls == 2, tostring(#w.httpCalls))
  check("humidity value untouched by missing field", w.deviceProps[ids.humidity].value == 55)
  check("humidity unit untouched", w.deviceProps[ids.humidity].unit == "%")
  check("humidity log untouched", w.deviceProps[ids.humidity].log == "55%")
  check("temperature DID update on the same poll", almostEqual(w.deviceProps[ids.temperature].value, 30.0),
    tostring(w.deviceProps[ids.temperature].value))
end

print("\n== 5. HTTP 503 (Weather Bridge has no data yet): no property updates, loop keeps polling ==")
do
  local w = newWorld({
    qa_vars = {weathrBridgeUrl = "http://weather-bridge:8090", pollInterval = "10"},
    http_responder = function() return 503, nil end,
  })
  w.init()
  check("18 children still created despite 503", #w.createdChildren == 18, tostring(#w.createdChildren))
  check("no property updates recorded", next(w.propUpdates) == nil)
  check("waiting-for-data logged", w.hasLog("waiting for data", "trace"))

  w.advance(10)
  check("poll loop still alive after a 503", #w.httpCalls == 2, tostring(#w.httpCalls))
  check("still no property updates after second 503", next(w.propUpdates) == nil)
end

print("\n== 6. createChildDevice failing for one sensor doesn't stop the others ==")
do
  local w = newWorld({
    qa_vars = {weathrBridgeUrl = "http://weather-bridge:8090"},
    http_responder = function() return 200, fullPayload() end,
  })
  local failName = SENSOR_NAMES.humidity
  local origCreate = w.QuickApp.createChildDevice
  w.QuickApp.createChildDevice = function(self, params, classRef)
    if params.name == failName then
      error("createChildDevice blocked (simulated failure for " .. failName .. ")")
    end
    return origCreate(self, params, classRef)
  end

  local ok = w.init()
  check("init did not raise past the pcall boundary", ok == true)
  check("17 of 18 children created", #w.createdChildren == 17, tostring(#w.createdChildren))
  check("failure was logged", w.hasLog("failed", "error"))
  check("failed sensor's name is in the error", w.hasLog(failName, "error"))

  local ids = keyToId(w)
  check("failed sensor has no child at all", ids.humidity == nil)
  check("a different sensor still got created and updated", ids.temperature ~= nil
    and almostEqual(w.deviceProps[ids.temperature].value, EXPECT_FULL.temperature.value))
  if failures > 0 then w.dump("partial create failure") end
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
