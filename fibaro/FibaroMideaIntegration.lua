--[[
    FibaroMideaIntegration — QuickApp for Fibaro HC3
    Polls a midea-bridge sidecar (FastAPI) and exposes Midea AC state
    as HC3 child devices. Sends commands back through the bridge for
    bidirectional control.

    The FibaroMQTTBridge picks up these child devices automatically and
    publishes their properties to MQTT — no direct MQTT code here.

    Scope isolation: all child-device class names use the prefix FMI_
    (Fibaro Midea Integration) to avoid global-namespace collisions with
    other QuickApps on the same HC3 instance.

    Child devices created per Midea AC unit:
      com.fibaro.temperatureSensor — indoor temp (+ thermostat mode/setpoint properties)
      com.fibaro.humiditySensor    — humidity (if reported by AC)

    Required QuickApp variables (set in QA settings):
      bridgeUrl     — URL of the midea-bridge sidecar (e.g. http://192.168.1.100:8001)
      deviceId      — Midea device ID (numeric, must match an "id" in MIDEA_DEVICES)
      pollInterval  — Seconds between state polls (default 30)

    To discover device IDs, tokens, and keys, see midea-bridge/README.md.
--]]

-- ============================================================
-- CONSTANTS
-- ============================================================

local SWING_MODE_NAMES = {
    [0]  = "Off",
    [12] = "Vertical",
    [3]  = "Horizontal",
    [15] = "Both",
}

local SWING_MODE_FROM_NAME = {
    ["Off"]        = 0,
    ["Vertical"]   = 12,
    ["Horizontal"] = 3,
    ["Both"]       = 15,
}

local FIBARO_MODE_MAP = {
    [1] = "Auto",
    [2] = "Cool",
    [3] = "Dry",
    [4] = "Heat",
    [5] = "Fan",
}

local MODE_FROM_FIBARO = {
    ["Auto"] = 1,
    ["Cool"] = 2,
    ["Dry"]  = 3,
    ["Heat"] = 4,
    ["Fan"]  = 5,
}

-- ============================================================
-- CHILD DEVICES
-- ============================================================

-- Temperature child — indoor temp + thermostat properties
class 'FMI_TemperatureChild' (QuickAppChild)

function FMI_TemperatureChild:__init(device)
    QuickAppChild.__init(self, device)
    self:trace("FMI_TemperatureChild initialized: " .. self.name)
end

local FMI_TemperatureChildClass = FMI_TemperatureChild

-- Humidity child — humidity percentage
class 'FMI_HumidityChild' (QuickAppChild)

function FMI_HumidityChild:__init(device)
    QuickAppChild.__init(self, device)
    self:trace("FMI_HumidityChild initialized: " .. self.name)
end

local FMI_HumidityChildClass = FMI_HumidityChild

-- ============================================================
-- QUICKAPP INIT
-- ============================================================

function QuickApp:onInit()
    self:debug("=== FibaroMideaIntegration starting ===")

    self.bridgeUrl    = self:getVariable("bridgeUrl") or ""
    self.deviceId     = self:getVariable("deviceId") or ""
    self.pollInterval = tonumber(self:getVariable("pollInterval")) or 30
    self._timers      = {}

    -- One client, reused for every poll and command. A client created
    -- per-request and left unreferenced is eligible for GC before its async
    -- response lands, which cancels the in-flight request — reuse avoids
    -- that failure mode entirely.
    self.http = net.HTTPClient()

    self.tempDevice     = nil
    self.humidityDevice = nil

    if self.bridgeUrl == "" or self.deviceId == "" then
        self:error("bridgeUrl and deviceId QuickApp variables must be set")
        self:updateProperty("log", "Config missing — set bridgeUrl + deviceId")
        return
    end

    -- Clear any stale log left by a previous failed start.
    self:updateProperty("log", "Connecting...")

    -- com.fibaro.thermostat cannot be created as a child device on HC3
    -- (framework crashes). Use temperatureSensor instead — the MQTT bridge
    -- picks up thermostat properties by name regardless of device type.
    self:initChildDevices({
        ["com.fibaro.temperatureSensor"] = FMI_TemperatureChildClass,
        ["com.fibaro.humiditySensor"]    = FMI_HumidityChildClass,
    })

    self:_rebuildDeviceMap()

    -- Deferred child creation outside onInit sandbox
    fibaro.setTimeout(0, function()
        self:_ensureChildren()
        self:_startPollLoop()
    end)
end

function QuickApp:_rebuildDeviceMap()
    self.tempDevice = nil
    self.humidityDevice = nil
    for _, child in pairs(self.childDevices) do
        if child.type == "com.fibaro.humiditySensor" then
            self.humidityDevice = child
        elseif child.type == "com.fibaro.temperatureSensor" then
            self.tempDevice = child
        end
    end
end

-- ============================================================
-- CHILD DEVICE CREATION
-- ============================================================

function QuickApp:_safeCreateChild(params, classRef)
    self:debug("_safeCreateChild: name=" .. tostring(params.name)
        .. " type=" .. tostring(params.type)
        .. " className=" .. tostring(params.className))
    local ok, childOrErr = pcall(self.createChildDevice, self, params, classRef)
    if ok and childOrErr then
        return childOrErr
    end
    self:error("createChildDevice failed for '" .. tostring(params.name)
        .. "': " .. tostring(childOrErr))
    return nil
end

function QuickApp:_ensureChildren()
    self:_rebuildDeviceMap()

    if not self.tempDevice then
        local child = self:_safeCreateChild({
            name      = "Midea AC",
            type      = "com.fibaro.temperatureSensor",
            className = "FMI_TemperatureChild",
        }, FMI_TemperatureChildClass)
        if child then
            child:setVariable("mideaDeviceId", self.deviceId)
            child:setVariable("mideaRole", "temperature")
            self.tempDevice = child
            self:debug("Created temperature child (HC3 " .. child.id .. ")")
        end
    end

    if not self.humidityDevice then
        local child = self:_safeCreateChild({
            name      = "Midea AC Humidity",
            type      = "com.fibaro.humiditySensor",
            className = "FMI_HumidityChild",
        }, FMI_HumidityChildClass)
        if child then
            child:setVariable("mideaDeviceId", self.deviceId)
            child:setVariable("mideaRole", "humidity")
            self.humidityDevice = child
            self:debug("Created humidity child (HC3 " .. child.id .. ")")
        end
    end
end

-- ============================================================
-- POLL LOOP
-- ============================================================

function QuickApp:_startPollLoop()
    self:_cancelTimer("pollLoop")
    self:_pollState()
end

function QuickApp:_pollState()
    local url = self.bridgeUrl .. "/devices/" .. self.deviceId .. "/state"
    self.http:request(url, {
        options = {
            method  = "GET",
            headers = { ["Accept"] = "application/json" },
            timeout = 10000,
        },
        success = function(resp)
            if resp.status == 200 then
                local ok, state = pcall(json.decode, resp.data)
                if ok and state then
                    self:_applyState(state)
                end
            else
                self:trace("Poll failed: HTTP " .. resp.status)
            end
            self:_schedulePoll()
        end,
        error = function(err)
            self:trace("Poll error: " .. tostring(err))
            self:_schedulePoll()
        end,
    })
end

function QuickApp:_schedulePoll()
    self._timers["pollLoop"] = fibaro.setTimeout(self.pollInterval * 1000, function()
        self:_pollState()
    end)
end

function QuickApp:_applyState(state)
    local temp = self.tempDevice
    if not temp then return end

    -- Indoor temperature
    if state.indoor_temp ~= nil then
        temp:updateProperty("value", state.indoor_temp)
    end

    -- Thermostat setpoint
    if state.target_temp ~= nil then
        temp:updateProperty("thermostatSetpoint", state.target_temp)
        temp:updateProperty("heatingThermostatSetpoint", state.target_temp)
    end

    -- Thermostat mode
    local mode = "Off"
    if state.power then
        mode = FIBARO_MODE_MAP[state.mode] or "Auto"
    end
    temp:updateProperty("thermostatMode", mode)

    -- Operating state: active if power is on, idle if off
    local opState = state.power and "cooling" or "idle"
    if state.power and state.mode == 4 then
        opState = "heating"
    end
    temp:updateProperty("thermostatOperatingState", opState)

    -- Fan mode
    local fanMode = "auto"
    if state.fan_speed and state.fan_speed ~= 102 then
        if state.fan_speed <= 40 then fanMode = "low"
        elseif state.fan_speed <= 60 then fanMode = "medium"
        else fanMode = "high" end
    end
    temp:updateProperty("thermostatFanMode", fanMode)

    -- Swing mode (stored as a QA variable for MQTT bridge pickup)
    local swingName = "Off"
    if state.swing_mode ~= nil then
        swingName = SWING_MODE_NAMES[state.swing_mode] or ("mode" .. tostring(state.swing_mode))
        self:setVariable("swingMode", swingName)
    end

    -- Log string for HC3 UI
    local parts = {}
    if state.indoor_temp ~= nil then
        table.insert(parts, string.format("%.1f°C", state.indoor_temp))
    end
    if state.target_temp ~= nil then
        table.insert(parts, string.format("→%.1f°C", state.target_temp))
    end
    table.insert(parts, "[" .. mode .. "]")
    if fanMode ~= "auto" then
        table.insert(parts, "fan:" .. fanMode)
    end
    if swingName ~= "Off" then
        table.insert(parts, "swing:" .. swingName)
    end
    local statusLog = table.concat(parts, " ")
    temp:updateProperty("log", statusLog)
    self:updateProperty("log", statusLog)

    -- Humidity child
    if self.humidityDevice and state.humidity ~= nil then
        self.humidityDevice:updateProperty("value", state.humidity)
    end
end

-- ============================================================
-- ACTION HANDLERS (bidirectional control)
-- ============================================================

function QuickApp:turnOn()
    self:_sendCommand({ power = true })
end

function QuickApp:turnOff()
    self:_sendCommand({ power = false })
end

function QuickApp:setThermostatSetpoint(value)
    self:_sendCommand({ target_temp = tonumber(value) })
end

-- HC3's standard cooling/heating setpoint action names. fibaro.call() dispatches
-- to a QuickApp method of exactly the name given, so without these aliases either
-- call is silently dropped as an unknown method — the bug that made
-- FibaroAutoCooling's original setpoint call a no-op. Mirrors
-- FibaroTadoThermostatIntegration.lua.
function QuickApp:setCoolingThermostatSetpoint(value)
    self:setThermostatSetpoint(value)
end

function QuickApp:setHeatingThermostatSetpoint(value)
    self:setThermostatSetpoint(value)
end

-- Start cooling and set the target temperature in a single bridge command.
-- Calling setThermostatMode("Cool") followed by setThermostatSetpoint(t) is two
-- POSTs contending on the bridge's per-device asyncio.Lock and two LAN round
-- trips, which hands SessionTracker an ambiguous interleave. The bridge's
-- send_command() assigns every field then calls apply() exactly once, so sending
-- them together produces one clean off→on transition at the right setpoint.
function QuickApp:setCoolAndSetpoint(value)
    local temp = tonumber(value)
    if not temp then
        self:warning("setCoolAndSetpoint: invalid value: " .. tostring(value))
        return
    end
    self:debug("setCoolAndSetpoint: " .. tostring(temp) .. "°C")
    self:_sendCommand({
        power       = true,
        mode        = MODE_FROM_FIBARO["Cool"],
        target_temp = temp,
    })
end

function QuickApp:setThermostatMode(mode)
    if mode == "Off" then
        self:_sendCommand({ power = false })
        return
    end
    local modeNum = MODE_FROM_FIBARO[mode]
    if modeNum then
        self:_sendCommand({ power = true, mode = modeNum })
    else
        self:warning("Unknown thermostat mode: " .. tostring(mode))
    end
end

function QuickApp:setThermostatFanMode(mode)
    local fanMap = { auto = 102, low = 40, medium = 60, high = 80 }
    local speed = fanMap[mode]
    if speed then
        self:_sendCommand({ fan_speed = speed })
    else
        self:warning("Unknown fan mode: " .. tostring(mode))
    end
end

-- Ventilation (Fan mode = 5): start with optional speed ("auto"|"low"|"medium"|"high")
function QuickApp:startVentilation(speed)
    local fanMap = { auto = 102, low = 40, medium = 60, high = 80 }
    local cmd = { power = true, mode = 5 }
    if speed and speed ~= "" then
        local fanSpeed = fanMap[speed]
        if fanSpeed then
            cmd.fan_speed = fanSpeed
        else
            self:warning("Unknown ventilation speed: " .. tostring(speed) .. " — ignoring speed")
        end
    end
    self:debug("startVentilation: speed=" .. tostring(speed))
    self:_sendCommand(cmd)
end

function QuickApp:stopVentilation()
    self:debug("stopVentilation")
    self:_sendCommand({ power = false })
end

-- Swing mode: "Off" | "Vertical" | "Horizontal" | "Both"
function QuickApp:setSwingMode(mode)
    local swingVal = SWING_MODE_FROM_NAME[mode]
    if swingVal ~= nil then
        self:debug("setSwingMode: " .. tostring(mode) .. " → " .. tostring(swingVal))
        self:_sendCommand({ swing_mode = swingVal })
    else
        self:warning("Unknown swing mode: " .. tostring(mode))
    end
end

function QuickApp:_sendCommand(payload)
    local url = self.bridgeUrl .. "/devices/" .. self.deviceId .. "/command"
    local body = json.encode(payload)
    self:debug("Sending command: " .. body)
    self.http:request(url, {
        options = {
            method  = "POST",
            headers = {
                ["Content-Type"] = "application/json",
                ["Accept"]       = "application/json",
            },
            data    = body,
            timeout = 15000,
        },
        success = function(resp)
            if resp.status == 200 then
                local ok, data = pcall(json.decode, resp.data)
                if ok and data and data.success and data.state then
                    self:_applyState(data.state)
                    self:debug("Command succeeded")
                elseif ok and data and not data.success then
                    self:warning("Command failed: " .. tostring(data.error))
                end
            else
                self:warning("Command HTTP " .. resp.status)
            end
            -- Re-poll after 2s to reflect actual state
            fibaro.setTimeout(2000, function() self:_pollState() end)
        end,
        error = function(err)
            self:error("Command error: " .. tostring(err))
        end,
    })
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
