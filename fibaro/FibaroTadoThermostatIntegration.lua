--[[
    FibaroTadoThermostatIntegration — QuickApp for Fibaro HC3
    Polls TadoLocal (local HomeKit bridge) and exposes thermostat data
    as HC3 child devices. The FibaroMQTTBridge picks up these child
    devices automatically and publishes their properties to MQTT —
    no direct MQTT code here.

    Scope isolation: all child-device class names use the prefix FTI_
    (Fibaro Tado Integration) to avoid global-namespace collisions with
    other QuickApps on the same HC3 instance.

    No auth required — TadoLocal runs on the LAN and exposes an
    unauthenticated REST API after one-time HomeKit pairing.

    Child devices created per Tado thermostat (keyed by device_id):
      com.fibaro.temperatureSensor — inside temp (+ mode, operating state properties)
      com.fibaro.temperatureSensor — setpoint
      com.fibaro.humiditySensor    — humidity

    Required QuickApp variables (set in QA settings):
      tadoLocalUrl  — TadoLocal REST API base URL (e.g. http://192.168.0.218:4407)
      pollInterval  — Seconds between polls (default 30)
--]]

-- ============================================================
-- CONSTANTS
-- ============================================================

local TADO_LOCAL_BASE = nil  -- set from QuickApp variable in onInit

-- ============================================================
-- CHILD DEVICES
-- ============================================================
-- Class names use the FTI_ prefix (Fibaro Tado Integration) to
-- guarantee no collisions with other QuickApps on this HC3.
-- HC3 runs async HTTP callbacks in a sandboxed environment where
-- globals set by the `class` macro may be unreachable. A local
-- captured immediately after definition is always accessible as
-- an upvalue by all closures in this file.

-- Thermostat zone — inside temp, setpoint, mode, operating state
class 'FTI_ThermostatZone' (QuickAppChild)

function FTI_ThermostatZone:__init(device)
    QuickAppChild.__init(self, device)
    self:trace("FTI_ThermostatZone initialized: " .. self.name)
end

function FTI_ThermostatZone:updateFromDP(dp)
end

local FTI_ThermostatZoneClass = FTI_ThermostatZone

-- Humidity zone — humidity percentage (heating zones)
class 'FTI_HumidityZone' (QuickAppChild)

function FTI_HumidityZone:__init(device)
    QuickAppChild.__init(self, device)
    self:trace("FTI_HumidityZone initialized: " .. self.name)
end

function FTI_HumidityZone:updateFromDP(dp)
end

local FTI_HumidityZoneClass = FTI_HumidityZone

-- ============================================================
-- QUICKAPP INIT
-- ============================================================

function QuickApp:onInit()
    self:debug("=== FibaroTadoThermostatIntegration starting ===")

    TADO_LOCAL_BASE = self:getVariable("tadoLocalUrl")
    if not TADO_LOCAL_BASE or TADO_LOCAL_BASE == "" then
        self:error("QuickApp variable 'tadoLocalUrl' is required (e.g. http://192.168.0.218:4407)")
        return
    end

    -- Clear any stale properties left by a previous QuickApp version.
    self:updateProperty("log", "Connecting...")
    self:updateProperty("thermostatSetpoint",        0)
    self:updateProperty("heatingThermostatSetpoint", 0)

    self.pollInterval    = tonumber(self:getVariable("pollInterval")) or 30
    self._timers         = {}
    self.deviceMap       = {}   -- device_id → { thermostat, humidity, setpoint }
    self._primaryDeviceId = nil  -- first discovered device_id; drives parent tile

    -- One client, reused for discovery, polling, and setpoint commands. A
    -- client created per-request and left unreferenced is eligible for GC
    -- before its async response lands, which cancels the in-flight request —
    -- reuse avoids that failure mode entirely.
    self.http = net.HTTPClient()

    -- com.fibaro.thermostat cannot be created as a child device on HC3
    -- (framework crashes at quickApp.lua:446). Use temperatureSensor
    -- instead — the MQTT bridge picks up thermostat properties by name
    -- regardless of device type.
    self:initChildDevices({
        ["com.fibaro.temperatureSensor"] = FTI_ThermostatZoneClass,
        ["com.fibaro.humiditySensor"]    = FTI_HumidityZoneClass,
    })

    -- Rebuild maps from already-existing child devices so we survive restarts.
    self:_rebuildDeviceMap()

    self:debug("TadoLocal URL: " .. TADO_LOCAL_BASE)
    self:startOperationLoop()
end

-- Iterate self.childDevices and rebuild self.deviceMap.
-- Classification: humiditySensor by type; temperatureSensor by tadoDeviceId
-- and tadoRole (thermostat/setpoint).
function QuickApp:_rebuildDeviceMap()
    self.deviceMap = {}
    for _, child in pairs(self.childDevices) do
        local devId = tonumber(child:getVariable("tadoDeviceId"))
        if devId then
            if not self.deviceMap[devId] then self.deviceMap[devId] = {} end
            if child.type == "com.fibaro.humiditySensor" then
                self.deviceMap[devId].humidity = child
            else
                local role = child:getVariable("tadoRole")
                if role == "setpoint" then
                    self.deviceMap[devId].setpoint = child
                else
                    self.deviceMap[devId].thermostat = child
                    if role == nil or role == "" then
                        child:setVariable("tadoRole", "thermostat")
                    end
                end
            end
            -- Restore primary device ID from the first entry found.
            if self._primaryDeviceId == nil then
                self._primaryDeviceId = devId
            end
        end
    end
end

-- ============================================================
-- OPERATION LOOP: discover thermostats -> poll
-- ============================================================

function QuickApp:startOperationLoop()
    self:debug("Starting operation loop ("
        .. self:_countTable(self.deviceMap) .. " device(s) already known)")
    -- Always discover, even when children already exist: _processThermostats
    -- only creates children for device_ids missing from deviceMap, so
    -- re-running it is idempotent for known devices and is how thermostats
    -- added to the Tado network after this QuickApp's first run get picked
    -- up — without it they'd never appear until every child was deleted.
    self:_discoverThermostats()
end

function QuickApp:_discoverThermostats()
    local url = TADO_LOCAL_BASE .. "/thermostats"
    self.http:request(url, {
        options = {
            method  = "GET",
        },
        success = function(resp)
            if resp.status == 200 then
                local ok, data = pcall(json.decode, resp.data)
                if ok and data then
                    local thermostats = data.thermostats or data
                    if #thermostats == 0 then
                        self:warning("No thermostats found — bridge may still be syncing")
                        self:_scheduleRetry("discover", 30000,
                            function() self:_discoverThermostats() end)
                        return
                    end
                    -- Schedule child creation outside the HTTP callback sandbox.
                    fibaro.setTimeout(0, function()
                        self:_processThermostats(thermostats)
                        self:_startPollLoop()
                    end)
                else
                    self:error("Failed to parse /thermostats response")
                    self:_scheduleRetry("discover", 30000,
                        function() self:_discoverThermostats() end)
                end
            else
                self:error("GET /thermostats failed: HTTP " .. resp.status)
                self:_scheduleRetry("discover", 30000,
                    function() self:_discoverThermostats() end)
            end
        end,
        error = function(err)
            self:error("GET /thermostats error: " .. tostring(err))
            self:_scheduleRetry("discover", 30000,
                function() self:_discoverThermostats() end)
        end,
    })
end

-- Safe wrapper around createChildDevice.  HC3 framework line 446 crashes
-- when child instantiation fails for any reason.  pcall absorbs the crash
-- and logs the real cause so the QuickApp stays alive.
function QuickApp:_safeCreateChild(params, classRef)
    self:debug("_safeCreateChild: name=" .. tostring(params.name)
        .. " type=" .. tostring(params.type)
        .. " className=" .. tostring(params.className)
        .. " classRef=" .. tostring(classRef))
    local ok, childOrErr = pcall(self.createChildDevice, self, params, classRef)
    if ok and childOrErr then
        return childOrErr
    end
    self:error("createChildDevice failed for '" .. tostring(params.name)
        .. "': " .. tostring(childOrErr))
    return nil
end

function QuickApp:_processThermostats(thermostats)
    -- HC3 may finish loading existing child devices after onInit returns.
    -- Re-scan self.childDevices here to pick up any children that weren't
    -- available during the onInit rebuild.
    self:_rebuildDeviceMap()

    local created = 0
    for _, thermo in ipairs(thermostats) do
        local devId = thermo.device_id
        local devName = type(thermo.zone_name) == "string" and thermo.zone_name
            or ("Tado " .. (thermo.serial_number or ("Device " .. devId)))

        if not self.deviceMap[devId] then
            self.deviceMap[devId] = {}
        end

        -- First zone discovered becomes the primary for the parent tile.
        if self._primaryDeviceId == nil then
            self._primaryDeviceId = devId
        end

        self:debug("Thermostat " .. devId .. ": " .. devName
            .. " (serial: " .. (thermo.serial_number or "?") .. ")")

        -- Create thermostat child if missing.
        if not self.deviceMap[devId].thermostat then
            local child = self:_safeCreateChild({
                name      = devName,
                type      = "com.fibaro.temperatureSensor",
                className = "FTI_ThermostatZone",
            }, FTI_ThermostatZoneClass)
            if child then
                child:setVariable("tadoDeviceId", tostring(devId))
                child:setVariable("tadoRole",     "thermostat")
                child:setVariable("tadoSerial",   thermo.serial_number or "")
                self.deviceMap[devId].thermostat = child
                created = created + 1
                self:debug("Created thermostat child '" .. devName
                    .. "' (device " .. devId .. " -> HC3 " .. child.id .. ")")
            end
        end

        -- Create humidity child if missing.
        if not self.deviceMap[devId].humidity then
            local child = self:_safeCreateChild({
                name      = devName .. " Humidity",
                type      = "com.fibaro.humiditySensor",
                className = "FTI_HumidityZone",
            }, FTI_HumidityZoneClass)
            if child then
                child:setVariable("tadoDeviceId", tostring(devId))
                self.deviceMap[devId].humidity = child
                created = created + 1
                self:debug("Created humidity child '" .. devName
                    .. " Humidity' (device " .. devId .. " -> HC3 " .. child.id .. ")")
            end
        end

        -- Create setpoint child if missing.
        if not self.deviceMap[devId].setpoint then
            local child = self:_safeCreateChild({
                name      = devName .. " Setpoint",
                type      = "com.fibaro.temperatureSensor",
                className = "FTI_ThermostatZone",
            }, FTI_ThermostatZoneClass)
            if child then
                child:setVariable("tadoDeviceId", tostring(devId))
                child:setVariable("tadoRole", "setpoint")
                self.deviceMap[devId].setpoint = child
                created = created + 1
                self:debug("Created setpoint child '" .. devName
                    .. " Setpoint' (device " .. devId .. " -> HC3 " .. child.id .. ")")
            end
        end
    end

    if created > 0 then
        self:debug("Created " .. created .. " new child device(s)")
    end
    local total = self:_countTable(self.deviceMap)
    self:debug("Device map: " .. total .. " thermostat(s) tracked")
end

-- ============================================================
-- POLL LOOP
-- ============================================================

function QuickApp:_startPollLoop()
    self:_cancelTimer("pollLoop")
    self:_pollThermostats()
end

-- Single GET /thermostats returns all devices with current state.
function QuickApp:_pollThermostats()
    local url = TADO_LOCAL_BASE .. "/thermostats"
    self.http:request(url, {
        options = {
            method  = "GET",
        },
        success = function(resp)
            if resp.status == 200 then
                local ok, data = pcall(json.decode, resp.data)
                if ok and data then
                    local thermostats = data.thermostats or data
                    for _, thermo in ipairs(thermostats) do
                        self:_processDeviceState(thermo.device_id, thermo.state)
                    end
                end
            else
                self:trace("Poll /thermostats: HTTP " .. resp.status)
            end
        end,
        error = function(err)
            self:trace("Poll /thermostats error: " .. tostring(err))
        end,
    })
    self._timers["pollLoop"] = fibaro.setTimeout(self.pollInterval * 1000, function()
        self:_pollThermostats()
    end)
end

function QuickApp:_processDeviceState(devId, state)
    local entry = self.deviceMap[devId]
    if not entry or not state then return end
    local thermostat    = entry.thermostat
    local humidityChild = entry.humidity

    local insideTemp = state.cur_temp_c
    local humidity   = state.hum_perc
    local setpoint   = state.target_temp_c
    local isHeating  = (state.cur_heating == 1)

    -- Map mode: 0=Off, 1=Heat
    local mode = (state.mode == 0) and "Off" or "Heat"

    -- Build status string shared by child thermostat log and parent tile log.
    local opState = isHeating and "heating" or "idle"
    local parts   = {}
    if insideTemp ~= nil then
        table.insert(parts, string.format("%.1f°C", insideTemp))
    end
    if setpoint ~= nil then
        table.insert(parts, string.format("→%.1f°C", setpoint))
    end
    table.insert(parts, opState)
    table.insert(parts, "[" .. mode .. "]")
    local statusLog = table.concat(parts, " ")

    -- Update thermostat child properties.
    if thermostat then
        if insideTemp ~= nil then
            thermostat:updateProperty("value", insideTemp)
        end
        if setpoint ~= nil then
            thermostat:updateProperty("thermostatSetpoint",        setpoint)
            thermostat:updateProperty("heatingThermostatSetpoint", setpoint)
        end
        thermostat:updateProperty("thermostatMode",           mode)
        thermostat:updateProperty("thermostatOperatingState", opState)
        thermostat:updateProperty("log",                      statusLog)
    end

    -- Mirror primary zone onto the parent QuickApp tile so the HC3 card
    -- shows live data and the setpoint slider is functional.
    if devId == self._primaryDeviceId then
        if setpoint ~= nil then
            self:updateProperty("thermostatSetpoint",        setpoint)
            self:updateProperty("heatingThermostatSetpoint", setpoint)
        end
        self:updateProperty("log", statusLog)
    end

    -- Update humidity child.
    if humidityChild and humidity ~= nil then
        humidityChild:updateProperty("value", humidity)
    end

    -- Update setpoint child.
    local setpointChild = entry.setpoint
    if setpointChild and setpoint ~= nil then
        setpointChild:updateProperty("value", setpoint)
        setpointChild:updateProperty("log", string.format("Setpoint: %.1f°C", setpoint))
    end
end

-- ============================================================
-- SETPOINT CONTROL
-- ============================================================
-- HC3 calls setThermostatSetpoint(value) when the user moves the slider on
-- a com.fibaro.thermostat parent device. We forward the new temperature to
-- TadoLocal via POST /thermostats/{device_id}/set?temperature={value}.

function QuickApp:setThermostatSetpoint(value)
    local temp = tonumber(value)
    if not temp then
        self:warning("setThermostatSetpoint: invalid value: " .. tostring(value))
        return
    end
    local devId = self._primaryDeviceId
    if not devId then
        self:warning("setThermostatSetpoint: no primary device discovered yet")
        return
    end
    local url = TADO_LOCAL_BASE .. "/thermostats/" .. tostring(devId)
        .. "/set?temperature=" .. tostring(temp)
    self:debug("setThermostatSetpoint: POST " .. url)
    self.http:request(url, {
        options = { method = "POST", timeout = 10000 },
        success = function(resp)
            if resp.status == 200 then
                self:debug("Setpoint updated to " .. tostring(temp) .. "°C")
                self:updateProperty("thermostatSetpoint",        temp)
                self:updateProperty("heatingThermostatSetpoint", temp)
                -- Re-poll shortly to confirm actual device state.
                self:_scheduleRetry("postSetpointPoll", 3000,
                    function() self:_pollThermostats() end)
            else
                self:warning("setThermostatSetpoint: HTTP " .. resp.status)
            end
        end,
        error = function(err)
            self:warning("setThermostatSetpoint error: " .. tostring(err))
        end,
    })
end

function QuickApp:setHeatingThermostatSetpoint(value)
    self:setThermostatSetpoint(value)
end

-- ============================================================
-- HELPERS
-- ============================================================

function QuickApp:_scheduleRetry(tag, delayMs, fn)
    self:_cancelTimer(tag)
    self._timers[tag] = fibaro.setTimeout(delayMs, fn)
end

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
