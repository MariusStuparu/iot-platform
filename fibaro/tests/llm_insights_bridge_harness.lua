-- Offline harness for FibaroLlmInsightsBridge.lua — see fibaro/tests/README.md.
--
-- Run from the repo root:  just test-lua      (or: lua fibaro/tests/llm_insights_bridge_harness.lua)
-- Point it at another copy: lua fibaro/tests/llm_insights_bridge_harness.lua /path/to/quickapp.lua
--
-- Base stub (class()/QuickAppChild/net.HTTPClient/timers/createChildDevice) is
-- copied from weather_bridge_harness.lua, per that file's header note that every
-- QuickApp harness here should reuse its plumbing rather than reinvent it.
-- Two things had to be added on top, because this script exercises behaviour
-- the sibling bridges don't:
--
--   * Faithful HC3 Global Variable semantics, reused from autocool_harness.lua
--     rather than weakened: fibaro.getGlobalVariable on a MISSING variable
--     returns "" (not nil/error); fibaro.setGlobalVariable on a MISSING
--     variable is a silent no-op; api.get("/globalVariables/<name>") is the
--     one call that can tell absence (nil, REST 404) from emptiness. This is
--     exactly why the script's _ensureGvOnce checks existence via api.get
--     before ever calling fibaro.setGlobalVariable — weakening the stub here
--     would hide the same class of bug the AutoCooling harness was built to
--     catch.
--
--   * Opt-in ASYNC HTTP. weather_bridge_harness's net.HTTPClient fires
--     success()/error() synchronously inside :request(), which makes
--     _pollInsights' self._polling overlap guard and the "Operation
--     canceled" retry path untestable (the previous request can never still
--     be "in flight" when the next tick runs). Passing `async_http = true`
--     makes :request() push {url, options, success, error} onto
--     w.pendingHttp instead of firing immediately; w.flushHttp(status, data)
--     pops the oldest entry and resolves it (status == nil means "fire the
--     error callback with `data` as the message", matching the sync
--     http_responder convention used elsewhere in this directory).
--
-- Same deliberate simplifications as the other harnesses: json.decode is a
-- passthrough when handed a table (fixtures build the "parsed" body
-- directly); json.encode/decode still round-trip real strings for anything
-- that needs it.

local SCRIPT = arg[1] or "fibaro/FibaroLlmInsightsBridge.lua"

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
    asyncHttp      = opts.async_http or false,
    pendingHttp    = {},              -- async mode: queued {url,options,success,error}
    createdChildren = {},             -- devices created via createChildDevice, in order
    existingChildren = opts.existing_children or {},  -- pre-populated before onInit
    nextChildId    = opts.next_child_id or 200,
    blockCreateChild = opts.block_create_child or false,
    -- ---- Global Variable state, faithful HC3 semantics (see autocool_harness.lua) ----
    gvs            = {},              -- name -> string value (absent key == does not exist)
    gvWrites       = {},              -- log of REAL fibaro.setGlobalVariable calls {t,name,value}
    gvDroppedWrites = {},             -- log of writes silently dropped (var never created)
    gvCreates      = {},              -- log of api.post("/globalVariables", ...) creations
    blockGvCreate  = opts.block_gv_create or false,
  }
  for name, value in pairs(opts.gvs or {}) do w.gvs[name] = value end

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

  -- ---- net.HTTPClient (sync by default; async when opts.async_http) ----
  env.net = {
    HTTPClient = function()
      local client = {}
      function client:request(url, spec)
        table.insert(w.httpCalls, {t = w.clock, url = url, options = spec.options})
        if w.asyncHttp then
          table.insert(w.pendingHttp, {url = url, options = spec.options, success = spec.success, error = spec.error})
        else
          local status, data = w.httpResponder(url, spec.options)
          if status == nil then
            if spec.error then spec.error(data or "connection failed") end
          else
            if spec.success then spec.success({status = status, data = data}) end
          end
        end
      end
      return client
    end,
  }

  -- Pop and resolve the oldest queued async request. status == nil fires the
  -- error callback with `data` as the message (same convention as
  -- http_responder above); otherwise fires success({status=status, data=data}).
  -- Returns false if the queue was empty.
  function w.flushHttp(status, data)
    local item = table.remove(w.pendingHttp, 1)
    if not item then return false end
    if status == nil then
      if item.error then item.error(data or "connection failed") end
    else
      if item.success then item.success({status = status, data = data}) end
    end
    return true
  end

  -- ---- fibaro.setTimeout / clearTimeout / global variables ----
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
    getGlobalVariable = function(name)
      -- HC3 hands back "" for a variable that does not exist.
      return w.gvs[name] or ""
    end,
    setGlobalVariable = function(name, value)
      -- HC3 silently drops writes to a variable that was never created.
      if w.gvs[name] == nil then
        table.insert(w.gvDroppedWrites, {t = w.clock, name = name, value = value})
        table.insert(w.logs, {t = w.clock, kind = "DROPPED_WRITE", msg = name})
        return
      end
      w.gvs[name] = tostring(value)
      table.insert(w.gvWrites, {t = w.clock, name = name, value = tostring(value)})
    end,
  }

  -- ---- api.* — the one call that can tell absence from emptiness ----
  env.api = {
    get = function(path)
      local name = path:match("^/globalVariables/(.+)$")
      if name then
        if w.gvs[name] == nil then return nil end   -- REST 404
        return {name = name, value = w.gvs[name]}
      end
      return nil
    end,
    post = function(path, body)
      if path == "/globalVariables" and body and body.name then
        if w.gvs[body.name] ~= nil then error("already exists") end
        if w.blockGvCreate then error("creation blocked") end
        w.gvs[body.name] = tostring(body.value)
        table.insert(w.gvCreates, {t = w.clock, name = body.name})
        return body
      end
      return nil
    end,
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

  function w.countLog(substr, kind)
    local n = 0
    for _, l in ipairs(w.logs) do
      if (not kind or l.kind == kind) and l.msg and tostring(l.msg):find(substr, 1, true) then n = n + 1 end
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
    for _, c in ipairs(w.httpCalls) do
      print(string.format("  +%5ds HTTP GET %s", c.t - (opts.start_time or 1785500000), c.url))
    end
    for _, g in ipairs(w.gvWrites) do
      print(string.format("  +%5ds GV SET %s = %q", g.t - (opts.start_time or 1785500000), g.name, g.value))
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

local function countKeys(t)
  local n = 0
  for _ in pairs(t) do n = n + 1 end
  return n
end

print("\n== 1. Missing apiBaseUrl: aborts before any child creation or HTTP call ==")
do
  local w = newWorld({})
  w.init()
  check("error logged", w.hasLog("apiBaseUrl", "error"))
  check("no child created", #w.createdChildren == 0)
  check("no HTTP call made", #w.httpCalls == 0)
  check("no GV touched", #w.gvWrites == 0 and #w.gvCreates == 0)
end

print("\n== 2. apiBaseUrl trailing slash stripped; no 'rooms' var -> only the two fixed children ==")
do
  local w = newWorld({
    qa_vars = {apiBaseUrl = "http://192.168.0.100:30800/", pollInterval = "60"},
  })
  w.init()
  check("trailing slash stripped", w.QuickApp.apiBaseUrl == "http://192.168.0.100:30800",
        tostring(w.QuickApp.apiBaseUrl))
  check("exactly two children created", #w.createdChildren == 2, tostring(#w.createdChildren))
  local names = {}
  for _, c in ipairs(w.createdChildren) do names[c.name] = true end
  check("battery child created", names["LLM Battery Alert"] == true)
  check("anomaly child created", names["LLM Anomaly"] == true)
  check("no per-room children", names["LLM  Digest"] == nil)
  check("gvNames has exactly 2 entries (battery, anomaly)", countKeys(w.QuickApp.gvNames) == 2,
        tostring(countKeys(w.QuickApp.gvNames)))
  check("no HTTP call before the 5s deferral fires", #w.httpCalls == 0)
end

print("\n== 3. rooms = \"Living Room, Kid's Bedroom\": 4 extra children, GV names sanitized ==")
do
  local w = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000", rooms = "Living Room, Kid's Bedroom"},
  })
  w.init()
  check("six children total (2 fixed + 2*2 rooms)", #w.createdChildren == 6, tostring(#w.createdChildren))

  local names = {}
  for _, c in ipairs(w.createdChildren) do names[c.name] = true end
  check("Living Room Digest child created", names["LLM Living Room Digest"] == true)
  check("Living Room Thermal child created", names["LLM Living Room Thermal"] == true)
  -- Display name uses the raw room string — the apostrophe is NOT stripped here,
  -- only in the derived keys below.
  check("Kid's Bedroom Digest child created (apostrophe preserved in display name)",
        names["LLM Kid's Bedroom Digest"] == true)
  check("Kid's Bedroom Thermal child created", names["LLM Kid's Bedroom Thermal"] == true)

  check("gvNames has 6 entries (2 fixed + 2*2 rooms)", countKeys(w.QuickApp.gvNames) == 6,
        tostring(countKeys(w.QuickApp.gvNames)))
  check("Living Room GV names", w.QuickApp.gvNames["digest_living_room"] == "LLM_Room_LivingRoom_Digest"
        and w.QuickApp.gvNames["thermal_living_room"] == "LLM_Room_LivingRoom_Thermal")
  -- NB: roomPascalKey() splits on runs of [%w]+, and an apostrophe is not a
  -- word character, so "Kid's Bedroom" tokenizes as "Kid", "s", "Bedroom" —
  -- the lone "s" becomes its own capitalized segment. Verified directly
  -- against the real function (see report): the produced key is
  -- "KidSBedroom", not the more intuitive "KidsBedroom". Asserting the real
  -- output here, not the prettier one.
  check("Kid's Bedroom GV names use the real (quirky) PascalCase key",
        w.QuickApp.gvNames["digest_kid_s_bedroom"] == "LLM_Room_KidSBedroom_Digest"
        and w.QuickApp.gvNames["thermal_kid_s_bedroom"] == "LLM_Room_KidSBedroom_Thermal",
        (w.QuickApp.gvNames["digest_kid_s_bedroom"] or "nil") .. " / " .. (w.QuickApp.gvNames["thermal_kid_s_bedroom"] or "nil"))
end

print("\n== 4. Full response updates every child + GV; anomaly value is 1 only for a non-empty string ==")
do
  local w = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000", rooms = "Living Room", pollInterval = "300"},
    http_responder = function()
      return 200, {
        status = "ok",
        battery_low_count = 2,
        battery_text = "2 devices are low on battery: Door Sensor, Motion Sensor",
        anomaly_text = "Unusual spike in kitchen power draw",
        digest_living_room_text = "Quiet day, temperature stable.",
        digest_living_room_age_minutes = 15,
        thermal_living_room_text = "Comfortable, no action needed.",
        thermal_living_room_age_minutes = 42,
      }
    end,
  })
  w.init()
  w.advance(5)   -- first poll is deferred 5s, not fired at onInit

  local battery = w.QuickApp.childMap["battery"]
  local anomaly = w.QuickApp.childMap["anomaly"]
  local digest  = w.QuickApp.childMap["digest_living_room"]
  local thermal = w.QuickApp.childMap["thermal_living_room"]

  check("battery value", w.deviceProps[battery.id].value == 2)
  check("battery log", w.deviceProps[battery.id].log == "2 devices are low on battery: Door Sensor, Motion Sensor")
  check("anomaly value == 1 for a non-empty string", w.deviceProps[anomaly.id].value == 1)
  check("anomaly log", w.deviceProps[anomaly.id].log == "Unusual spike in kitchen power draw")
  check("digest value == age minutes", w.deviceProps[digest.id].value == 15)
  check("digest log", w.deviceProps[digest.id].log == "Quiet day, temperature stable.")
  check("thermal value == age minutes", w.deviceProps[thermal.id].value == 42)
  check("thermal log", w.deviceProps[thermal.id].log == "Comfortable, no action needed.")

  check("battery GV set", w.gvs["LLM_Battery_Text"] == "2 devices are low on battery: Door Sensor, Motion Sensor")
  check("anomaly GV set", w.gvs["LLM_Anomaly_Text"] == "Unusual spike in kitchen power draw")
  check("digest GV set", w.gvs["LLM_Room_LivingRoom_Digest"] == "Quiet day, temperature stable.")
  check("thermal GV set", w.gvs["LLM_Room_LivingRoom_Thermal"] == "Comfortable, no action needed.")
  check("all 4 GVs were created (lazy ensure)", #w.gvCreates == 4, tostring(#w.gvCreates))
  if failures > 0 then w.dump("full response") end
end

print("\n== 4b. Anomaly value is 0 when anomaly_text is absent or not a string ==")
do
  local w1 = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000"},
    http_responder = function() return 200, {status = "ok", battery_low_count = 0} end,  -- anomaly_text absent
  })
  w1.init(); w1.advance(5)
  local anomaly1 = w1.QuickApp.childMap["anomaly"]
  check("absent anomaly_text -> value 0", w1.deviceProps[anomaly1.id].value == 0)
  check("GV still written (as empty string)", w1.gvs["LLM_Anomaly_Text"] == "")

  local w2 = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000"},
    http_responder = function() return 200, {status = "ok", battery_low_count = 0, anomaly_text = 42} end, -- non-string
  })
  w2.init(); w2.advance(5)
  local anomaly2 = w2.QuickApp.childMap["anomaly"]
  check("non-string anomaly_text -> value 0", w2.deviceProps[anomaly2.id].value == 0)

  local w3 = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000"},
    http_responder = function() return 200, {status = "ok", battery_low_count = 0, anomaly_text = ""} end, -- empty string
  })
  w3.init(); w3.advance(5)
  local anomaly3 = w3.QuickApp.childMap["anomaly"]
  check("empty-string anomaly_text -> value 0", w3.deviceProps[anomaly3.id].value == 0)
end

print("\n== 5. Global Variable writes skip no-op updates (_lastGvValue cache) ==")
do
  local w = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000"},
  })
  w.init()
  local data = {status = "ok", battery_low_count = 0, battery_text = "All clear", anomaly_text = "Nothing unusual"}

  w.QuickApp:_updateChildren(data)
  local writesAfterFirst = #w.gvWrites
  check("first call wrote GVs", writesAfterFirst > 0, tostring(writesAfterFirst))

  w.QuickApp:_updateChildren(data)   -- identical data again
  check("second call with identical data wrote nothing new",
        #w.gvWrites == writesAfterFirst, tostring(#w.gvWrites) .. " vs " .. tostring(writesAfterFirst))

  -- Sanity: a genuinely changed value DOES get written again.
  data.battery_text = "3 devices are now low on battery"
  w.QuickApp:_updateChildren(data)
  check("changed value produces a new write", #w.gvWrites > writesAfterFirst)
end

print("\n== 6. HTTP 503 leaves children untouched; reschedules a full pollInterval later ==")
do
  local w = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000", pollInterval = "20"},
    http_responder = function() return 503, nil end,
  })
  w.init()
  w.advance(5)   -- first poll fires
  check("one poll so far", #w.httpCalls == 1, tostring(#w.httpCalls))

  local battery = w.QuickApp.childMap["battery"]
  check("no value written on 503", (w.deviceProps[battery.id] or {}).value == nil)
  check("no log written on 503", (w.deviceProps[battery.id] or {}).log == nil)

  w.advance(19)   -- total 24s since start; less than 5 + 20
  check("still one poll just before the full interval elapses", #w.httpCalls == 1, tostring(#w.httpCalls))
  w.advance(2)    -- total 26s; past 5 + 20
  check("second poll fires only after a full pollInterval", #w.httpCalls == 2, tostring(#w.httpCalls))
end

print("\n== 7. Overlap guard: no second HTTP call while a poll is still in flight (async) ==")
do
  local w = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000", pollInterval = "20"},
    async_http = true,
  })
  w.init()
  w.advance(5)   -- poll #1 fires and is left unresolved
  check("poll #1 fired", #w.httpCalls == 1)
  check("poll #1 is queued, unresolved", #w.pendingHttp == 1)
  check("_polling is true while in flight", w.QuickApp._polling == true)

  -- NOTE: under the script's own scheduling, _schedulePoll (the only thing
  -- that arms a new timer) runs exclusively from inside the success/error
  -- callback — so as long as poll #1 never resolves, no second timer is ever
  -- armed and the guard can't be reached by the clock alone. That is exactly
  -- the "dead code as far as a synchronous harness can see" problem the task
  -- called out; the async queue only gets us halfway; to actually enter the
  -- `if self._polling then ... end` branch we still have to simulate the
  -- kind of stray/duplicate trigger the comment worries about (leftover
  -- timer from a restart, a second external call, etc.) by invoking
  -- _pollInsights() directly while #1 is outstanding.
  w.advance(25)   -- past when a poll #2 driven by the normal timer chain would fire, if one existed
  check("no second HTTP call fired purely from advancing the clock", #w.httpCalls == 1, tostring(#w.httpCalls))

  w.QuickApp:_pollInsights()   -- simulate a stray/duplicate trigger while #1 is in flight
  check("guard logged the skip", w.hasLog("still in flight", "trace"))
  check("guard did NOT issue a second HTTP call", #w.httpCalls == 1, tostring(#w.httpCalls))

  -- The guard's own reschedule (pollInterval later) fires normal skips again
  -- as long as #1 stays unresolved.
  w.advance(20)
  check("still no second HTTP call while #1 remains unresolved", #w.httpCalls == 1, tostring(#w.httpCalls))

  -- Resolve poll #1 — normal polling should resume.
  w.flushHttp(200, {status = "ok", battery_low_count = 0})
  check("_polling cleared after resolution", w.QuickApp._polling == false)
  w.advance(20)   -- full pollInterval after resolution
  check("a new poll fires once the previous one resolved", #w.httpCalls == 2, tostring(#w.httpCalls))
end

print("\n== 8. \"Operation canceled\" retries at 15s, not a full pollInterval; log is deduped ==")
do
  local w = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000", pollInterval = "300"},
    http_responder = function() return nil, "Operation canceled: request aborted" end,
  })
  w.init()
  w.advance(5)   -- poll #1 fires and is immediately canceled
  check("one poll so far", #w.httpCalls == 1)
  check("retry-in-15s logged once", w.countLog("retrying in 15s", "debug") == 1,
        tostring(w.countLog("retrying in 15s", "debug")))

  w.advance(14)
  check("no retry yet at 14s", #w.httpCalls == 1, tostring(#w.httpCalls))
  w.advance(2)   -- past 15s
  check("retry fired at ~15s, not pollInterval (300s)", #w.httpCalls == 2, tostring(#w.httpCalls))

  -- Second cancellation in a row: no duplicate debug line (still exactly one).
  check("second cancellation did not add a second debug line",
        w.countLog("retrying in 15s", "debug") == 1, tostring(w.countLog("retrying in 15s", "debug")))

  w.advance(16)
  check("third poll after the second cancel's 15s retry", #w.httpCalls == 3, tostring(#w.httpCalls))
end

print("\n== 8b. A non-cancel error reschedules a full pollInterval, not 15s ==")
do
  local w = newWorld({
    qa_vars = {apiBaseUrl = "http://api:8000", pollInterval = "50"},
    http_responder = function() return nil, "Network unreachable" end,
  })
  w.init()
  w.advance(5)
  check("one poll so far", #w.httpCalls == 1)
  w.advance(16)   -- past what would be the cancel-retry window (15s), well short of pollInterval
  check("no retry yet at 16s (not the 15s cancel path)", #w.httpCalls == 1, tostring(#w.httpCalls))
  w.advance(35)   -- total 5 + 16 + 35 = 56s, past 5 + 50
  check("retry fires only after the full pollInterval", #w.httpCalls == 2, tostring(#w.httpCalls))
end

print(string.format("\n%d passed, %d failed\n", passes, failures))
os.exit(failures == 0 and 0 or 1)
