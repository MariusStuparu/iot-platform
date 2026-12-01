--[[
    FibaroLlmInsightsBridge — QuickApp for Fibaro HC3
    Polls the IoT Platform API /insights/llm/summary endpoint and exposes
    LLM-generated insights as HC3 child devices AND Global Variables for
    use in automations.

    The summary endpoint returns a flat JSON object with today's + yesterday's
    insights from the llm-analyst service. HTTP 503 means no insights yet.

    Fixed child devices (always created):
      LLM Battery Alert  (com.fibaro.multilevelSensor)
        value = number of devices with low battery (0 = ok, >0 = alert)
        log   = LLM battery status description
        unit  = "devices"

      LLM Anomaly        (com.fibaro.multilevelSensor)
        value = 1 if an anomaly is currently flagged, else 0
        log   = LLM anomaly description
        unit  = "anomalies"

    Per-room child devices (one pair per room listed in 'rooms' variable):
      LLM {Room} Digest  (com.fibaro.multilevelSensor)
        value = minutes since the digest was produced by llm-analyst
        log   = LLM room summary text
        unit  = "min"

      LLM {Room} Thermal (com.fibaro.multilevelSensor)
        value = minutes since the thermal assessment was produced
        log   = LLM thermal comfort text
        unit  = "min"

    Children are identified by a 'childRole' QuickApp variable stored on each
    child. This survives QA restarts without creating duplicates.

    Global Variables (auto-created):
      HC3 block-scene editor only filters on a child device's numeric 'value'
      property — the 'log' text is display-only. To drive automations from
      the insight prose, this QA mirrors each text into a Global Variable:

        LLM_Anomaly_Text              — current anomaly insight (or "")
        LLM_Battery_Text              — current battery insight (or "")
        LLM_Room_{PascalName}_Digest  — per-room digest prose
        LLM_Room_{PascalName}_Thermal — per-room thermal prose

      {PascalName} strips spaces/punctuation from the room name, e.g.
      "Living Room" -> "LivingRoom". Use these in block scenes via the
      "Global variable" condition ("equals"/"not equals"/"contains").

    Required QuickApp variables (set in QA settings):
      apiBaseUrl    — IoT Platform API base URL (e.g. http://192.168.0.100:30800)
      pollInterval  — Seconds between polls (default 300)
      rooms         — Comma-separated room names to track (optional)
                      e.g. "Living Room,Bedroom,Kitchen"
                      Must match the room names as stored in the HC3 device registry.
--]]

-- ============================================================
-- CHILD DEVICE CLASS
-- ============================================================

class 'FLI_Sensor' (QuickAppChild)

function FLI_Sensor:__init(device)
    QuickAppChild.__init(self, device)
    self:trace("FLI_Sensor initialized: " .. self.name)
end

local FLI_SensorClass = FLI_Sensor

-- ============================================================
-- HELPERS
-- ============================================================

-- Sanitize a room name to a flat key segment identical to the Python _room_key()
-- in api/app/routers/llm_insights.py.
-- "Living Room" -> "living_room"
local function roomKey(name)
    local key = name:lower():gsub("[^a-z0-9]+", "_")
    key = key:gsub("^_+", ""):gsub("_+$", "")
    return key
end

-- Sanitize a room name to a PascalCase segment for Global Variable names.
-- "Living Room" -> "LivingRoom", "Kid's Bedroom" -> "KidsBedroom"
local function roomPascalKey(name)
    local pascal = ""
    for word in name:gmatch("[%w]+") do
        if #word > 0 then
            pascal = pascal .. word:sub(1, 1):upper() .. word:sub(2):lower()
        end
    end
    return pascal
end

-- Split a comma-separated string into a trimmed list of non-empty strings.
local function splitRooms(s)
    local rooms = {}
    for part in s:gmatch("[^,]+") do
        local trimmed = part:match("^%s*(.-)%s*$")
        if trimmed ~= "" then
            rooms[#rooms + 1] = trimmed
        end
    end
    return rooms
end

-- ============================================================
-- QUICKAPP
-- ============================================================

function QuickApp:onInit()
    self:debug("=== FibaroLlmInsightsBridge starting ===")

    self.apiBaseUrl = self:getVariable("apiBaseUrl")
    if not self.apiBaseUrl or self.apiBaseUrl == "" then
        self:error("QuickApp variable 'apiBaseUrl' is required (e.g. http://192.168.0.100:30800)")
        return
    end
    -- Strip trailing slash
    self.apiBaseUrl = self.apiBaseUrl:gsub("/+$", "")

    self.pollInterval = tonumber(self:getVariable("pollInterval")) or 300

    local roomsVar = self:getVariable("rooms") or ""
    self.rooms = splitRooms(roomsVar)
    if #self.rooms > 0 then
        self:debug("Tracking rooms: " .. table.concat(self.rooms, ", "))
    end

    self._timers       = {}
    self.childMap      = {}   -- childRole -> child device reference
    self.gvNames       = {}   -- childRole -> Global Variable name
    self._polling      = false
    self._cancelNoted  = false  -- suppress duplicate "Operation canceled" traces
    self._lastGvValue  = {}   -- GV name -> last value we wrote (skip no-op sets)
    self._gvEnsured    = {}   -- GV name -> true once create-if-missing ran

    -- One client, reused for every poll. A client created per-request and left
    -- unreferenced is eligible for GC before its async response lands, which
    -- cancels the in-flight request — likely a contributor to the "Operation
    -- canceled" errors this file already works around below with retries.
    self.http = net.HTTPClient()

    self:initChildDevices({
        ["com.fibaro.multilevelSensor"] = FLI_SensorClass,
    })

    self:_buildGvMap()
    self:_rebuildChildMap()
    self:_ensureChildren()
    self:_startPollLoop()
end

-- ============================================================
-- CHILD MANAGEMENT
-- ============================================================

-- Returns the ordered list of child specs expected for the current config.
function QuickApp:_childSpecs()
    local specs = {
        {
            role  = "battery",
            name  = "LLM Battery Alert",
            unit  = "devices",
        },
        {
            role  = "anomaly",
            name  = "LLM Anomaly",
            unit  = "anomalies",
        },
    }
    for _, room in ipairs(self.rooms) do
        local key = roomKey(room)
        specs[#specs + 1] = {
            role  = "digest_" .. key,
            name  = "LLM " .. room .. " Digest",
            unit  = "min",
        }
        specs[#specs + 1] = {
            role  = "thermal_" .. key,
            name  = "LLM " .. room .. " Thermal",
            unit  = "min",
        }
    end
    return specs
end

-- Scan existing children and index them by their stored 'childRole' variable.
function QuickApp:_rebuildChildMap()
    self.childMap = {}
    for _, child in pairs(self.childDevices) do
        local role = child:getVariable("childRole")
        if role and role ~= "" then
            self.childMap[role] = child
            self:trace("Mapped child '" .. child.name .. "' -> role '" .. role .. "'")
        end
    end
    self:debug("Child map rebuilt: " .. self:_countTable(self.childMap) .. " child(ren)")
end

-- Create any child devices that are not yet present.
function QuickApp:_ensureChildren()
    local created = 0
    for _, spec in ipairs(self:_childSpecs()) do
        if not self.childMap[spec.role] then
            local child = self:_safeCreateChild({
                name      = spec.name,
                type      = "com.fibaro.multilevelSensor",
                className = "FLI_Sensor",
            }, FLI_SensorClass)
            if child then
                child:setVariable("childRole", spec.role)
                if spec.unit ~= "" then
                    child:updateProperty("unit", spec.unit)
                end
                self.childMap[spec.role] = child
                created = created + 1
                self:debug("Created child '" .. spec.name .. "' (role=" .. spec.role .. ", HC3 " .. child.id .. ")")
            end
        else
            -- Keep unit in sync when the spec changes (e.g. old "" -> new "min").
            local child = self.childMap[spec.role]
            if spec.unit ~= "" then
                child:updateProperty("unit", spec.unit)
            end
        end
    end
    if created > 0 then
        self:debug("Created " .. created .. " new child device(s)")
    end
end

function QuickApp:_safeCreateChild(params, classRef)
    local ok, childOrErr = pcall(self.createChildDevice, self, params, classRef)
    if ok and childOrErr then
        return childOrErr
    end
    self:error("createChildDevice failed for '" .. tostring(params.name)
        .. "': " .. tostring(childOrErr))
    return nil
end

-- ============================================================
-- GLOBAL VARIABLES (text insights for block-scene conditions)
-- ============================================================

-- Build the role -> GV name map alongside the child specs.
function QuickApp:_buildGvMap()
    self.gvNames = {
        battery = "LLM_Battery_Text",
        anomaly = "LLM_Anomaly_Text",
    }
    for _, room in ipairs(self.rooms) do
        local key    = roomKey(room)
        local pascal = roomPascalKey(room)
        if pascal ~= "" then
            self.gvNames["digest_"  .. key] = "LLM_Room_" .. pascal .. "_Digest"
            self.gvNames["thermal_" .. key] = "LLM_Room_" .. pascal .. "_Thermal"
        end
    end
end

-- Lazily ensure a GV exists the first time we need to write it.
-- Done lazily (rather than eagerly in onInit) because a burst of synchronous
-- api.get/api.post calls at startup competes with the first net.HTTPClient
-- request and causes HC3 to cancel it.
function QuickApp:_ensureGvOnce(name)
    if self._gvEnsured[name] then return end
    self._gvEnsured[name] = true
    local getOk, existing = pcall(api.get, "/globalVariables/" .. name)
    if getOk and existing then return end
    local postOk, err = pcall(api.post, "/globalVariables", {
        name     = name,
        value    = "",
        isEnum   = false,
        readOnly = false,
    })
    if postOk then
        self:debug("Created Global Variable '" .. name .. "'")
    else
        self:trace("Could not create GV '" .. name .. "': " .. tostring(err))
    end
end

-- Write a GV, but only if the value actually changed.
-- Fibaro's json.decode represents JSON null as a sentinel (non-string, non-nil)
-- value. Guard here so callers don't have to.
function QuickApp:_setGv(name, value)
    if not name then return end
    if type(value) ~= "string" then value = "" end
    if self._lastGvValue[name] == value then return end
    self:_ensureGvOnce(name)
    self._lastGvValue[name] = value
    -- Wrap in a closure so the string values are captured as upvalues; calling
    -- fibaro.setGlobalVariable directly via pcall(fn, a, b) confuses the HC3
    -- SDK argument parser on some firmwares ("type of function" error).
    local ok, err = pcall(function()
        fibaro.setGlobalVariable(name, value)
    end)
    if not ok then
        self:trace("Failed to set GV '" .. name .. "': " .. tostring(err))
    end
end

-- ============================================================
-- POLL LOOP
-- ============================================================

-- Start polling after a short delay so child-device init events (one per child)
-- finish draining the QA thread before we fire the first HTTP request. Without
-- this, HC3's internal scheduler cancels the in-flight request mid-flight.
function QuickApp:_startPollLoop()
    self:_cancelTimer("pollLoop")
    self._timers["pollLoop"] = fibaro.setTimeout(5000, function()
        self:_pollInsights()
    end)
end

-- Schedule the next poll. delayMs lets us retry quickly after a cancel instead
-- of waiting a full pollInterval.
function QuickApp:_schedulePoll(delayMs)
    self:_cancelTimer("pollLoop")
    self._timers["pollLoop"] = fibaro.setTimeout(delayMs, function()
        self:_pollInsights()
    end)
end

function QuickApp:_pollInsights()
    -- Skip this tick if the previous request is still outstanding — overlapping
    -- HTTP calls are the main trigger for HC3's "Operation canceled" errors.
    if self._polling then
        self:trace("LLM Insights: previous poll still in flight, skipping this tick")
        self:_schedulePoll(self.pollInterval * 1000)
        return
    end
    self._polling   = true
    self._pollStart = os.time()

    local url = self.apiBaseUrl .. "/insights/llm/summary"
    self:debug("LLM Insights: GET " .. url)
    self.http:request(url, {
        options = {
            method  = "GET",
            timeout = 30000,
        },
        success = function(resp)
            self._polling = false
            if resp.status == 200 then
                local ok, data = pcall(json.decode, resp.data)
                if ok and data and data.status == "ok" then
                    self._cancelNoted = false
                    self:_updateChildren(data)
                else
                    self:trace("LLM Insights: failed to parse response")
                end
            elseif resp.status == 503 then
                self:trace("LLM Insights: no insights available yet (waiting for llm-analyst)")
            else
                self:trace("LLM Insights: HTTP " .. resp.status)
            end
            self:_schedulePoll(self.pollInterval * 1000)
        end,
        error = function(err)
            self._polling = false
            local elapsed = os.time() - (self._pollStart or os.time())
            local msg = tostring(err or ""):lower()
            local canceled = msg:find("cancel") ~= nil
            if canceled then
                if not self._cancelNoted then
                    self._cancelNoted = true
                    self:debug(string.format(
                        "LLM Insights: request canceled after %ds (url=%s) — retrying in 15s",
                        elapsed, url))
                end
                -- Retry quickly so a one-off cancel doesn't cost 5 minutes of data.
                self:_schedulePoll(15000)
            else
                self:trace(string.format(
                    "LLM Insights poll error after %ds: %s", elapsed, tostring(err)))
                self:_schedulePoll(self.pollInterval * 1000)
            end
        end,
    })
end

-- ============================================================
-- UPDATE CHILDREN FROM FLAT RESPONSE
-- ============================================================

function QuickApp:_updateChildren(data)
    -- Battery alert — value drives automations (0 = ok, >0 = devices need attention)
    local batteryChild = self.childMap["battery"]
    if batteryChild then
        local count = data.battery_low_count
        if count ~= nil then
            batteryChild:updateProperty("value", count)
            batteryChild:updateProperty("unit", "devices")
        end
        local text = data.battery_text
        if type(text) == "string" then
            batteryChild:updateProperty("log", text)
        end
        self:_setGv(self.gvNames["battery"], text)
    end

    -- Anomaly — value = 1 if an anomaly is flagged, 0 otherwise.
    local anomalyChild = self.childMap["anomaly"]
    if anomalyChild then
        local text = type(data.anomaly_text) == "string" and data.anomaly_text or nil
        local hasAnomaly = (text ~= nil and text ~= "") and 1 or 0
        anomalyChild:updateProperty("value", hasAnomaly)
        if text ~= nil then
            anomalyChild:updateProperty("log", text)
        end
        self:_setGv(self.gvNames["anomaly"], text)
    end

    -- Per-room digest and thermal.
    -- Child 'value' is the freshness (minutes since llm-analyst produced the
    -- insight) so HC3 block scenes can alert on stale insights via value > N.
    for _, room in ipairs(self.rooms) do
        local key = roomKey(room)

        local digestChild  = self.childMap["digest_"  .. key]
        local thermalChild = self.childMap["thermal_" .. key]

        local digestRaw    = data["digest_"  .. key .. "_text"]
        local thermalRaw   = data["thermal_" .. key .. "_text"]
        local digestText   = type(digestRaw)  == "string" and digestRaw  or nil
        local thermalText  = type(thermalRaw) == "string" and thermalRaw or nil
        local digestAge    = data["digest_"  .. key .. "_age_minutes"]
        local thermalAge   = data["thermal_" .. key .. "_age_minutes"]

        if digestChild then
            digestChild:updateProperty("value", digestAge or 0)
            if digestText ~= nil then
                digestChild:updateProperty("log", digestText)
            end
            self:_setGv(self.gvNames["digest_" .. key], digestText)
        end

        if thermalChild then
            thermalChild:updateProperty("value", thermalAge or 0)
            if thermalText ~= nil then
                thermalChild:updateProperty("log", thermalText)
            end
            self:_setGv(self.gvNames["thermal_" .. key], thermalText)
        end
    end

    self:updateProperty("log", "Updated: " .. os.date("%H:%M:%S"))
end

-- ============================================================
-- HELPERS
-- ============================================================

function QuickApp:_cancelTimer(tag)
    if self._timers and self._timers[tag] then
        fibaro.clearTimeout(self._timers[tag])
        self._timers[tag] = nil
    end
end

function QuickApp:_countTable(t)
    local c = 0
    for _ in pairs(t) do c = c + 1 end
    return c
end
