-- Offline harness for FibaroMQTTBridge.lua — see fibaro/tests/README.md.
--
-- Run from the repo root:  just test-lua      (or: lua fibaro/tests/mqtt_bridge_harness.lua)
-- Point it at another copy: lua fibaro/tests/mqtt_bridge_harness.lua /path/to/quickapp.lua
--
-- This is a sibling in the QuickApp-harness family (after
-- weather_bridge_harness.lua), but MQTTBridge is
-- shaped differently: it doesn't use net.HTTPClient at all — it
-- opens an mqtt.Client.connect(...) connection with addEventListener-style
-- callbacks, and it drives ALL of its HC3-side state (devices, profiles,
-- global variables, scenes) through synchronous api.get(path) polling rather
-- than a single flat HTTP fetch. So on top of the usual class()/QuickAppChild
-- /timer plumbing (copied verbatim from the sibling harness — see its
-- header comment for why), this harness adds two stubs of its own:
--   * mqtt.Client.connect(host, opts) -> a fake client whose
--     :addEventListener(name, fn) records listeners by name (invoke them
--     directly, e.g. client._listeners["connected"]({}), to simulate broker
--     events) and whose :publish(topic, payload, opts) records every attempt
--     in w.published and returns ok/err via a settable w.publishResponder.
--   * a path-aware api.get(path), dispatched through a settable
--     w.apiResponder(path) so each test can serve /devices, /rooms/{id},
--     /profiles, /globalVariables, /scenes independently (unhandled paths
--     return nil, matching HC3's "failed request" behaviour).
-- plugin.mainDeviceId is stubbed as a fixed constant (100).
--
-- Two deliberate simplifications versus the real hub, both harmless for the
-- logic under test:
--   * mqtt.Client.connect and client:publish resolve synchronously — nothing
--     here has a code path that depends on a broker round-trip racing a
--     timer (the real HC3 mqtt module is event-driven, but every listener
--     the script registers is invoked directly by the test, so there's
--     nothing to race).
--   * json.decode is a passthrough when handed a table: test fixtures build
--     the "parsed" api.get() response directly instead of round-tripping
--     through real JSON text. json.encode/decode still do a real string
--     round-trip for anything that legitimately needs one — here, that's
--     every outgoing mqtt:publish payload, which the script builds with its
--     own self:encodeJSON (== json.encode) and which tests decode back with
--     this file's own json.decode to assert on fields.

local SCRIPT = arg[1] or "fibaro/FibaroMQTTBridge.lua"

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
    deviceVars     = {},
    deviceProps    = {},
    propUpdates    = {},
    createdChildren = {},
    existingChildren = opts.existing_children or {},
    nextChildId    = opts.next_child_id or 200,
    -- MQTT-specific state
    published      = {},              -- ordered log of every client:publish attempt: {t=, topic=, payload=, opts=}
    publishResponder = opts.publish_responder or function(topic, payload, pubOpts) return true end,
    mqttConnects   = {},               -- ordered log of every mqtt.Client.connect call: {t=, host=, opts=}
    mqttClient     = nil,              -- the most recently constructed fake client
    -- HC3 REST API state
    apiResponder   = opts.api_responder or function(path) return nil end,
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
  function QuickAppChild:updateFromDP(dp) end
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

  -- ---- mqtt.Client.connect ----
  env.mqtt = {
    Client = {
      connect = function(host, connOpts)
        local client = {_listeners = {}, _host = host, _opts = connOpts}
        function client:addEventListener(name, fn)
          self._listeners[name] = fn
        end
        function client:publish(topic, payload, pubOpts)
          table.insert(w.published, {t = w.clock, topic = topic, payload = payload, opts = pubOpts})
          local ok, err = w.publishResponder(topic, payload, pubOpts)
          if ok == nil then ok = true end
          return ok, err
        end
        table.insert(w.mqttConnects, {t = w.clock, host = host, opts = connOpts})
        w.mqttClient = client
        return client
      end,
    },
  }

  -- ---- plugin.mainDeviceId ----
  env.plugin = {mainDeviceId = 100}

  -- ---- fibaro.setTimeout / clearTimeout ----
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

  -- ---- api.* (path-aware; dispatches to w.apiResponder, settable per test) ----
  env.api = {
    get = function(path) return w.apiResponder(path) end,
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

  -- Find the most recent published entry for a given topic (nil if none).
  function w.lastPublish(topic)
    for i = #w.published, 1, -1 do
      if w.published[i].topic == topic then return w.published[i] end
    end
    return nil
  end

  -- Count published entries whose topic matches a plain-text prefix.
  function w.countPublishedPrefix(prefix)
    local n = 0
    for _, p in ipairs(w.published) do
      if p.topic:sub(1, #prefix) == prefix then n = n + 1 end
    end
    return n
  end

  function w.dump(label)
    print("--- " .. label .. " ---")
    for _, l in ipairs(w.logs) do
      print(string.format("  +%5ds [%s/%s] %s", l.t - (opts.start_time or 1785500000), tostring(l.id), l.kind, l.msg))
    end
    for _, u in ipairs(w.propUpdates) do
      print(string.format("  +%5ds PROP %s.%s = %s", u.t - (opts.start_time or 1785500000), tostring(u.id), u.name, tostring(u.value)))
    end
    for _, p in ipairs(w.published) do
      print(string.format("  +%5ds PUB %s = %s", p.t - (opts.start_time or 1785500000), p.topic, tostring(p.payload)))
    end
    for _, c in ipairs(w.mqttConnects) do
      print(string.format("  +%5ds CONNECT %s", c.t - (opts.start_time or 1785500000), tostring(c.host)))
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

-- Shared device fixture builder: a mix of supported / unsupported / excluded
-- devices, used by the refreshDeviceCache tests and reused (mutated) by the
-- polling tests below.
local function baseDevicesFixture()
  return {
    {id = 10, type = "com.fibaro.temperatureSensor", name = "Living Room Temp", roomID = 5,
      properties = {value = 21.0}},
    {id = 11, type = "com.fibaro.humiditySensor", name = "Living Room Humidity", roomID = 5,
      properties = {value = 55}},
    {id = 12, type = "com.fibaro.electricMeter", name = "AC Amp Meter", roomID = 5,
      properties = {value = 1.2}},
    {id = 13, type = "com.fibaro.electricMeter", name = "AC Volt Meter", roomID = 5,
      properties = {value = 230}},
    {id = 14, type = "com.fibaro.electricMeter", name = "Kitchen Meter", roomID = 5,
      properties = {value = 5}},               -- neither "amp" nor "volt" in name
    {id = 15, type = "com.fibaro.philipsHueLight", name = "Hue Lamp", roomID = 0,
      properties = {brightness = 128}},        -- roomID 0 => no room lookup, no roomName
    {id = 16, type = "com.fibaro.temperatureSensor", name = "WS90 Outdoor Temp", roomID = 5,
      properties = {value = 18.0}},            -- excluded prefix "WS90"
    {id = 18, type = "com.fibaro.binarySwitch", name = "LLM Insight Light", roomID = 5,
      properties = {}},                        -- excluded prefix "LLM"
    {id = 19, type = "com.fibaro.genericSensor", name = "Unsupported Type", roomID = 5,
      properties = {}},                        -- not in SUPPORTED_TYPES at all
  }
end

local function roomsResponder(roomCallLog)
  return function(path)
    if path == "/rooms/5" then
      table.insert(roomCallLog, path)
      return {id = 5, name = "Living Room"}
    elseif path == "/rooms/0" then
      table.insert(roomCallLog, path)
      return {id = 0, name = "n/a"}
    end
    return nil
  end
end

print("\n== 1. refreshDeviceCache: type filter, excluded prefixes, room resolution ==")
do
  local devices = baseDevicesFixture()
  local roomCalls = {}
  local rooms = roomsResponder(roomCalls)
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker", pollInterval = "9999"},
    api_responder = function(path)
      if path == "/devices" then return devices end
      return rooms(path)
    end,
  })
  w.init()

  local cache = w.QuickApp.deviceCache
  check("cached: temperatureSensor (10)", cache[10] ~= nil)
  check("cached: humiditySensor (11)", cache[11] ~= nil)
  check("cached: electricMeter amp (12)", cache[12] ~= nil)
  check("cached: electricMeter volt (13)", cache[13] ~= nil)
  check("cached: philipsHueLight (15)", cache[15] ~= nil)
  check("excluded: WS90-prefixed name (16) despite supported type", cache[16] == nil)
  check("excluded: LLM-prefixed name (18)", cache[18] == nil)
  check("skipped: unsupported type (19)", cache[19] == nil)
  check("exactly 6 devices cached", (function() local n=0; for _ in pairs(cache) do n=n+1 end; return n end)() == 6,
    tostring((function() local n=0; for _ in pairs(cache) do n=n+1 end; return n end)()))

  check("roomName resolved for roomID>0", cache[10].roomName == "Living Room")
  check("roomName nil for roomID==0 (no lookup)", cache[15].roomName == nil)
  local sawRoom0 = false
  for _, p in ipairs(roomCalls) do if p == "/rooms/0" then sawRoom0 = true end end
  check("no /rooms/0 call made for roomID==0 device", not sawRoom0)
  if failures > 0 then w.dump("refreshDeviceCache") end
end

print("\n== 2. onDevicePropertyUpdated is a no-op while not yet connected ==")
do
  local devices = baseDevicesFixture()
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker"},
    api_responder = function(path)
      if path == "/devices" then return devices end
      if path == "/rooms/5" then return {id = 5, name = "Living Room"} end
      return nil
    end,
  })
  w.init()
  check("not connected right after init", w.QuickApp.connected == false)

  w.QuickApp:onDevicePropertyUpdated({data = {id = 10, property = "value", newValue = 22.0}})
  check("no publish while disconnected", #w.published == 0, tostring(#w.published))
  check("skip logged", w.hasLog("skipped (not connected)"))
end

print("\n== 3. After connected: untracked property and unknown device are no-ops ==")
do
  local devices = baseDevicesFixture()
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker"},
    api_responder = function(path)
      if path == "/devices" then return devices end
      if path == "/rooms/5" then return {id = 5, name = "Living Room"} end
      if path == "/devices/999" then return nil end   -- deleted/unknown device
      return nil
    end,
  })
  w.init()
  w.mqttClient._listeners["connected"]({})
  check("connected now true", w.QuickApp.connected == true)

  w.QuickApp:onDevicePropertyUpdated({data = {id = 10, property = "icon", newValue = "foo"}})
  check("untracked property: no publish", #w.published == 1, tostring(#w.published))  -- only the retained online publish so far
  check("untracked property filtered, logged", w.hasLog("filtered out (untracked property"))

  w.QuickApp:onDevicePropertyUpdated({data = {id = 999, property = "value", newValue = 5}})
  check("unknown device: no publish", #w.published == 1, tostring(#w.published))
  check("unknown device filtered, logged", w.hasLog("filtered out (unknown/unsupported device"))
end

print("\n== 4. After connected: unit inference on genuine property changes ==")
do
  local devices = baseDevicesFixture()
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker"},
    api_responder = function(path)
      if path == "/devices" then return devices end
      if path == "/rooms/5" then return {id = 5, name = "Living Room"} end
      return nil
    end,
  })
  w.init()
  w.mqttClient._listeners["connected"]({})

  w.QuickApp:onDevicePropertyUpdated({data = {id = 10, property = "value", newValue = 22.5}})
  local p10 = w.lastPublish("fibaro/devices/10/properties/value")
  local d10 = p10 and json.decode(p10.payload)
  check("temperatureSensor unit is °C", d10 and d10.unit == "°C", d10 and tostring(d10.unit))
  check("temperatureSensor value passed through", d10 and d10.value == 22.5)

  w.QuickApp:onDevicePropertyUpdated({data = {id = 11, property = "value", newValue = 60}})
  local d11 = json.decode(w.lastPublish("fibaro/devices/11/properties/value").payload)
  check("humiditySensor unit is %", d11.unit == "%", tostring(d11.unit))

  w.QuickApp:onDevicePropertyUpdated({data = {id = 12, property = "value", newValue = 1.5}})
  local d12 = json.decode(w.lastPublish("fibaro/devices/12/properties/value").payload)
  check("electricMeter named 'AC Amp Meter' -> unit A", d12.unit == "A", tostring(d12.unit))

  w.QuickApp:onDevicePropertyUpdated({data = {id = 13, property = "value", newValue = 231}})
  local d13 = json.decode(w.lastPublish("fibaro/devices/13/properties/value").payload)
  check("electricMeter named 'AC Volt Meter' -> unit V", d13.unit == "V", tostring(d13.unit))

  w.QuickApp:onDevicePropertyUpdated({data = {id = 14, property = "value", newValue = 6}})
  local d14 = json.decode(w.lastPublish("fibaro/devices/14/properties/value").payload)
  check("electricMeter named 'Kitchen Meter' (no amp/volt) -> no unit", d14.unit == nil, tostring(d14.unit))

  w.QuickApp:onDevicePropertyUpdated({data = {id = 15, property = "brightness", newValue = 128}})
  local d15 = json.decode(w.lastPublish("fibaro/devices/15/properties/brightness").payload)
  check("brightness rescaled 0-255 -> 0-100 (128 -> 50)", d15.value == 50, tostring(d15.value))
  check("brightness unit is %", d15.unit == "%", tostring(d15.unit))
  if failures > 0 then w.dump("unit inference") end
end

print("\n== 5. pollDevices: first observation is a baseline (no publish), a real change publishes exactly once ==")
do
  local dev = {id = 30, type = "com.fibaro.temperatureSensor", name = "Test Sensor", roomID = 0,
    properties = {value = 20.0}}
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker"},
    api_responder = function(path)
      if path == "/devices" then return {dev} end
      return nil
    end,
  })
  w.init()
  -- Isolate pollDevices from the connected-event side effects (retained
  -- online publish, heartbeat) tested elsewhere; only the connected flag
  -- gates whether pollDevices does anything.
  w.QuickApp.connected = true

  w.QuickApp:pollDevices()
  check("first poll: no publish (baseline)", #w.published == 0, tostring(#w.published))

  w.QuickApp:pollDevices()
  check("second poll, same value: still no publish", #w.published == 0, tostring(#w.published))

  dev.properties.value = 23.5
  w.QuickApp:pollDevices()
  check("third poll, changed value: exactly one publish", #w.published == 1, tostring(#w.published))
  local d = json.decode(w.published[1].payload)
  check("published the new value", d.value == 23.5, tostring(d.value))

  w.QuickApp:pollDevices()
  check("fourth poll, same (new) value again: still just one publish total", #w.published == 1, tostring(#w.published))
end

print("\n== 6. onMQTTConnected: retained online + heartbeat; heartbeat only publishes while connected ==")
do
  local devices = baseDevicesFixture()
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker"},
    api_responder = function(path)
      if path == "/devices" then return devices end
      if path == "/rooms/5" then return {id = 5, name = "Living Room"} end
      return nil
    end,
  })
  w.init()
  w.mqttClient._listeners["connected"]({})

  local online = w.lastPublish("fibaro/status/connection")
  check("retained online status published", online ~= nil)
  check("online payload correct", online and online.payload:find('"status":"online"', 1, true) ~= nil)
  check("online publish is qos1/retain", online and online.opts.qos == 1 and online.opts.retain == true)

  w.advance(60)
  local hb1 = w.lastPublish("fibaro/status/heartbeat")
  check("heartbeat published at +60s", hb1 ~= nil)
  local hbData = hb1 and json.decode(hb1.payload)
  check("heartbeat status=alive", hbData and hbData.status == "alive")
  check("heartbeat quickAppId == plugin.mainDeviceId (100)", hbData and hbData.quickAppId == 100, hbData and tostring(hbData.quickAppId))
  check("heartbeat deviceCount == cached device count (6)", hbData and hbData.deviceCount == 6, hbData and tostring(hbData.deviceCount))

  local countBefore = #w.published
  w.mqttClient._listeners["closed"]({})
  check("disconnected", w.QuickApp.connected == false)
  w.advance(60)
  check("heartbeat loop still ticking but publishes nothing while disconnected",
    #w.published == countBefore, string.format("%d -> %d", countBefore, #w.published))
end

print("\n== 7. Reconnect backoff doubles and caps at maxReconnectDelay (60s) ==")
do
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker"},
    api_responder = function() return nil end,
  })
  w.init()
  check("one connect from onInit", #w.mqttConnects == 1)

  local expectedDelays = {1, 2, 4, 8, 16, 32, 60, 60}
  local priorConnectCount = #w.mqttConnects
  for step, delayAtStepStart in ipairs(expectedDelays) do
    check("reconnectDelay before step " .. step .. " is " .. delayAtStepStart,
      w.QuickApp.reconnectDelay == delayAtStepStart, tostring(w.QuickApp.reconnectDelay))
    w.mqttClient._listeners["closed"]({})
    check("connected=false after closed event (step " .. step .. ")", w.QuickApp.connected == false)
    w.advance(delayAtStepStart)
    check("connect count incremented after backoff step " .. step,
      #w.mqttConnects == priorConnectCount + 1, tostring(#w.mqttConnects))
    priorConnectCount = #w.mqttConnects
  end
  check("delay capped at maxReconnectDelay=60 after repeated doubling", w.QuickApp.reconnectDelay == 60)
end

print("\n== 8. 'error' event also schedules a reconnect, but does NOT itself clear self.connected ==")
do
  local devices = baseDevicesFixture()
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker"},
    api_responder = function(path)
      if path == "/devices" then return devices end
      if path == "/rooms/5" then return {id = 5, name = "Living Room"} end
      return nil
    end,
  })
  w.init()
  w.mqttClient._listeners["connected"]({})
  check("connected before error", w.QuickApp.connected == true)

  w.mqttClient._listeners["error"]({error = "simulated socket error"})
  check("error logged", w.hasLog("MQTT error", "error"))
  -- Surprising-but-real: unlike the "closed" handler, the "error" handler
  -- never sets self.connected = false itself — it only calls
  -- scheduleReconnect(). So immediately after an error event, self.connected
  -- is still whatever it was before (true here), until the eventual
  -- reconnect's "connected" event — or a "closed" event — changes it.
  check("connected flag NOT cleared by the error event itself", w.QuickApp.connected == true)

  local connectsBefore = #w.mqttConnects
  w.advance(w.QuickApp.reconnectDelay)
  check("reconnect still happens after the error's backoff delay", #w.mqttConnects == connectsBefore + 1)
end

print("\n== 9. mqtt:publish returning false logs an error instead of crashing ==")
do
  local devices = baseDevicesFixture()
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker"},
    api_responder = function(path)
      if path == "/devices" then return devices end
      if path == "/rooms/5" then return {id = 5, name = "Living Room"} end
      return nil
    end,
    publish_responder = function(topic, payload, pubOpts)
      if topic:sub(1, #"fibaro/devices/") == "fibaro/devices/" then
        return false, "simulated broker rejection"
      end
      return true
    end,
  })
  local ok = w.init()
  check("init did not raise", ok == true)
  w.mqttClient._listeners["connected"]({})

  w.QuickApp:onDevicePropertyUpdated({data = {id = 10, property = "value", newValue = 25.0}})
  check("publish failure logged via self:error", w.hasLog("mqtt:publish failed", "error"))
  check("failure log names the topic", w.hasLog("fibaro/devices/10/properties/value", "error"))
  check("no uncaught Lua error surfaced", not w.hasLog("", "ERROR"))
end

print("\n== 10. System pollers: profile / globalVariables / scenes baseline behaviour ==")
do
  local devicesFixture = {
    {id = 40, type = "com.fibaro.temperatureSensor", name = "Office Temp", roomID = 0,
      properties = {value = 21.0}},
  }
  local profilesFixture = {activeProfile = 1, profiles = {{id = 1, name = "Home"}, {id = 2, name = "Away"}}}
  local varsFixture = {{name = "AC_MODE", value = "off", readOnly = false}}
  local scenesFixture = {{id = 55, name = "Morning Routine", runningInstances = 0, enabled = true}}

  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker", pollInterval = "10"},
    api_responder = function(path)
      if path == "/devices" then return devicesFixture end
      if path == "/profiles" then return profilesFixture end
      if path == "/globalVariables" then return varsFixture end
      if path == "/scenes" then return scenesFixture end
      return nil
    end,
  })
  w.init()
  w.mqttClient._listeners["connected"]({})
  local afterConnectCount = #w.published   -- retained online publish already happened

  -- --- Tick 1 (t=+10s): first observation of everything ---
  w.advance(10)
  check("device value: baseline, no publish yet", w.countPublishedPrefix("fibaro/devices/") == 0)
  check("profile: publishes on its very first observation (lastProfile starts nil, not baseline-guarded)",
    w.lastPublish("fibaro/system/profile") ~= nil)
  check("globalVariables: explicitly skips publish on first observation",
    w.countPublishedPrefix("fibaro/system/variables/") == 0)
  -- Actual (and, versus the task's assumption, surprising) behaviour: pollScenes's
  -- guard is `if prev == nil or prev ~= running then publish end` — the
  -- `prev == nil` arm means it does NOT skip the first observation the way
  -- pollGlobalVariables does. It publishes immediately on tick 1.
  check("scenes: publishes on first observation too (prev==nil short-circuits the guard)",
    w.lastPublish("fibaro/system/scenes/55") ~= nil)

  local profilePub1 = w.lastPublish("fibaro/system/profile")
  local pd1 = json.decode(profilePub1.payload)
  check("profile payload names the active profile", pd1.profileName == "Home", tostring(pd1.profileName))

  local scenePub1 = w.lastPublish("fibaro/system/scenes/55")
  local sd1 = json.decode(scenePub1.payload)
  check("scene payload: running=false on tick 1", sd1.running == false)

  -- --- Tick 2 (t=+20s): profile unchanged, var changed, scene changed, device changed ---
  devicesFixture[1].properties.value = 22.5
  varsFixture[1].value = "cooling"
  scenesFixture[1].runningInstances = 1
  w.advance(10)

  check("device value changed: exactly one device publish now", w.countPublishedPrefix("fibaro/devices/") == 1)
  check("profile unchanged: still only the one profile publish from tick 1",
    w.countPublishedPrefix("fibaro/system/profile") == 1)
  check("globalVariable changed from a non-nil baseline: now publishes",
    w.countPublishedPrefix("fibaro/system/variables/") == 1)
  local varPub = w.lastPublish("fibaro/system/variables/AC_MODE")
  local vd = json.decode(varPub.payload)
  check("published globalVariable value is the new one", vd.value == "cooling", tostring(vd.value))
  check("scene state changed (stopped -> running): second scene publish",
    w.countPublishedPrefix("fibaro/system/scenes/") == 2)
  local scenePub2 = w.lastPublish("fibaro/system/scenes/55")
  local sd2 = json.decode(scenePub2.payload)
  check("scene payload: running=true on tick 2", sd2.running == true)

  -- --- Tick 3 (t=+30s): nothing changes anywhere ---
  w.advance(10)
  check("device unchanged: still just one device publish", w.countPublishedPrefix("fibaro/devices/") == 1)
  check("profile unchanged: still just one profile publish", w.countPublishedPrefix("fibaro/system/profile") == 1)
  check("var unchanged: still just one var publish", w.countPublishedPrefix("fibaro/system/variables/") == 1)
  check("scene unchanged: still just two scene publishes", w.countPublishedPrefix("fibaro/system/scenes/") == 2)

  if failures > 0 then w.dump("system pollers") end
end

print("\n== 11. getVariable-default quirk: 'mqttBroker or default' never actually falls back on real HC3 ==")
do
  -- getVariable's HC3-accurate stub (matching the sibling harnesses) returns
  -- "" for a variable that was never set, not nil. The script's own
  -- `self:getVariable("mqttBroker") or "192.168.1.100"` pattern therefore
  -- never reaches its fallback: "" is truthy in Lua. This isn't something to
  -- "fix" in the harness — it documents genuine on-hub behaviour.
  local w = newWorld({qa_vars = {}, api_responder = function() return nil end})
  w.init()
  check("mqttBroker ends up empty string, not the coded default", w.QuickApp.mqttBroker == "",
    tostring(w.QuickApp.mqttBroker))
  -- tonumber()-guarded vars (mqttPort, pollInterval) are unaffected: tonumber("")
  -- is nil, so their `or <default>` fallback DOES work.
  check("mqttPort still falls back correctly (tonumber(\"\")==nil)", w.QuickApp.mqttPort == 1884)
end

print("\n== 12. Connect options: keepAlivePeriod (HC3's key), not the ignored keepAlive ==")
do
  local w = newWorld({qa_vars = {mqttBroker = "test-broker"}, api_responder = function() return nil end})
  w.init()
  local opts = w.mqttConnects[1].opts
  check("keepAlivePeriod = 60", opts.keepAlivePeriod == 60, tostring(opts.keepAlivePeriod))
  check("no stale keepAlive key", opts.keepAlive == nil)
end

-- Shared setup for the watchdog scenarios: connected, with the given PUBACK behaviour.
local function connectedWorld()
  local devices = baseDevicesFixture()
  local w = newWorld({
    qa_vars = {mqttBroker = "test-broker"},
    api_responder = function(path)
      if path == "/devices" then return devices end
      if path == "/rooms/5" then return {id = 5, name = "Living Room"} end
      return nil
    end,
  })
  w.init()
  w.mqttClient._listeners["connected"]({})
  return w
end

print("\n== 13. Heartbeat is QoS 1; watchdog stays disarmed when the firmware never emits 'published' ==")
do
  local w = connectedWorld()
  w.advance(60)
  local hb = w.lastPublish("fibaro/status/heartbeat")
  check("heartbeat published with qos 1", hb and hb.opts.qos == 1, hb and tostring(hb.opts.qos))
  w.advance(600)
  check("no PUBACK ever: still one connection, no abandon", #w.mqttConnects == 1, tostring(#w.mqttConnects))
  check("still connected", w.QuickApp.connected == true)
  check("ten more heartbeats published", w.countPublishedPrefix("fibaro/status/heartbeat") == 11,
    tostring(w.countPublishedPrefix("fibaro/status/heartbeat")))
end

print("\n== 14. Acknowledged heartbeats keep the connection; a missing PUBACK abandons and reconnects ==")
do
  local w = connectedWorld()
  local client1 = w.mqttClient
  client1._listeners["published"]({})       -- PUBACK for the retained online status: arms the watchdog
  check("armed log", w.hasLog("watchdog armed"))
  for _ = 1, 3 do
    w.advance(60)
    client1._listeners["published"]({})     -- broker acks each heartbeat
  end
  check("acked heartbeats: no reconnect", #w.mqttConnects == 1)

  w.advance(60)                             -- heartbeat 4 published, never acked (zombie socket)
  check("unacked heartbeat alone does not abandon yet", #w.mqttConnects == 1)
  w.advance(60)                             -- next tick finds it still pending
  check("abandon logged", w.hasLog("presumed dead", "warn"))
  check("connected cleared", w.QuickApp.connected == false)
  w.advance(w.QuickApp.reconnectDelay)
  check("exactly one reconnect", #w.mqttConnects == 2, tostring(#w.mqttConnects))

  -- A late "closed" from the zombie must not schedule a second reconnect or
  -- clobber the new connection's state.
  local client2 = w.mqttClient
  client2._listeners["connected"]({})
  client1._listeners["closed"]({})
  check("stale client's closed ignored: still connected", w.QuickApp.connected == true)
  w.advance(120)
  check("stale client's closed ignored: no extra connect", #w.mqttConnects == 2, tostring(#w.mqttConnects))
  check("watchdog re-disarmed on the new connection (no PUBACK yet), no abandon",
    w.QuickApp.connected == true)
end

print("\n== 15. Reconnects do not stack heartbeat loops ==")
do
  local w = connectedWorld()
  for _ = 1, 3 do
    w.mqttClient._listeners["closed"]({})
    w.advance(w.QuickApp.reconnectDelay)
    w.mqttClient._listeners["connected"]({})
  end
  local before = w.countPublishedPrefix("fibaro/status/heartbeat")
  w.advance(60)
  check("one heartbeat per minute after 3 reconnects",
    w.countPublishedPrefix("fibaro/status/heartbeat") - before == 1,
    tostring(w.countPublishedPrefix("fibaro/status/heartbeat") - before))
end

print("\n== 16. 'error' followed by 'closed' for one failure schedules a single reconnect ==")
do
  local w = connectedWorld()
  w.mqttClient._listeners["error"]({error = "socket reset"})
  w.mqttClient._listeners["closed"]({})
  w.advance(10)
  check("one reconnect, not two", #w.mqttConnects == 2, tostring(#w.mqttConnects))
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
