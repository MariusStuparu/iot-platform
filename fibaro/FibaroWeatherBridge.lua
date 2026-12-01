--[[
    FibaroWeatherBridge — QuickApp for Fibaro HC3
    Polls the Weather Bridge HTTP endpoint and exposes WS90 weather
    station data as HC3 child devices (virtual sensors).

    HC3's MQTT library only supports publishing, not subscribing.
    This QuickApp polls the Weather Bridge service which caches
    the latest Zigbee2MQTT payload.

    Child devices created (all com.fibaro.multilevelSensor):
      WS90 Temperature, WS90 Humidity, WS90 Luminosity,
      WS90 Pressure, WS90 Wind Speed, WS90 Wind Direction, WS90 UV Index,
      WS90 Gust Speed, WS90 Precipitation, WS90 Dew Point, WS90 Wind Chill,
      WS90 Humidex, WS90 Apparent Temp, WS90 Heat Stress,
      WS90 Rain Rate, WS90 Pressure Trend,
      WS90 Rain Status (0/1), WS90 Rain Intensity (0=None 1=Low 2=Medium 3=High)

    Required QuickApp variables (set in QA settings):
      weathrBridgeUrl  — Weather Bridge base URL (e.g. http://192.168.0.219:30806 —
                          the rpi5-server node IP + weather-bridge's NodePort)
      pollInterval      — Seconds between polls (default 30)
--]]

-- ============================================================
-- SENSOR DEFINITIONS
-- ============================================================

-- Convert kPa to mmHg (1 kPa = 7.50062 mmHg)
local function kpaToMmhg(v) return v * 7.50062 end

-- Convert boolean (Lua true/false or string "true"/"false") to 0/1
local function boolToNum(v) return (v == true or v == "true") and 1 or 0 end

local SENSOR_DEFS = {
    { key = "temperature",     name = "WS90 Temperature",    unit = "°C",    format = "%.1f°C" },
    { key = "humidity",        name = "WS90 Humidity",       unit = "%",     format = "%.0f%%" },
    { key = "illuminance",     name = "WS90 Luminosity",     unit = "lux",   format = "%.0f lux" },
    { key = "pressure",        name = "WS90 Pressure",       unit = "mmHg",  format = "%.1f mmHg", convert = kpaToMmhg },
    { key = "wind_speed",      name = "WS90 Wind Speed",     unit = "m/s",   format = "%.1f m/s" },
    { key = "wind_direction",  name = "WS90 Wind Direction", unit = "°",     format = "%.0f°" },
    { key = "uv_index",        name = "WS90 UV Index",       unit = "UV",    format = "%.0f" },
    { key = "gust_speed",      name = "WS90 Gust Speed",     unit = "m/s",   format = "%.1f m/s" },
    { key = "precipitation",   name = "WS90 Precipitation",  unit = "mm",    format = "%.1f mm" },
    { key = "dew_point",       name = "WS90 Dew Point",      unit = "°C",    format = "%.1f°C" },
    { key = "wind_chill",      name = "WS90 Wind Chill",     unit = "°C",    format = "%.1f°C" },
    { key = "humidex",         name = "WS90 Humidex",        unit = "°C",    format = "%.1f°C" },
    { key = "apparent_temperature", name = "WS90 Apparent Temp", unit = "°C", format = "%.1f°C" },
    { key = "heat_stress",     name = "WS90 Heat Stress",    unit = "%",     format = "%.0f%%" },
    { key = "rain_rate",       name = "WS90 Rain Rate",      unit = "mm/h",  format = "%.1f mm/h" },
    { key = "pressure_trend",  name = "WS90 Pressure Trend", unit = "mmHg/h", format = "%.2f mmHg/h", convert = kpaToMmhg },
    { key = "rain_status",    name = "WS90 Rain Status",    unit = "",       format = "%d",           convert = boolToNum },
    { key = "rain_intensity", name = "WS90 Rain Intensity", unit = "",       format = "%d",           logLabels = {"None", "Low", "Medium", "High"} },
}

-- ============================================================
-- CHILD DEVICE CLASS
-- ============================================================

class 'FWB_WeatherSensor' (QuickAppChild)

function FWB_WeatherSensor:__init(device)
    QuickAppChild.__init(self, device)
    self:trace("FWB_WeatherSensor initialized: " .. self.name)
end

function FWB_WeatherSensor:updateFromDP(dp)
end

local FWB_WeatherSensorClass = FWB_WeatherSensor

-- ============================================================
-- QUICKAPP
-- ============================================================

function QuickApp:onInit()
    self:debug("=== FibaroWeatherBridge starting ===")

    self.weathrBridgeUrl = self:getVariable("weathrBridgeUrl")
    if not self.weathrBridgeUrl or self.weathrBridgeUrl == "" then
        self:error("QuickApp variable 'weathrBridgeUrl' is required (e.g. http://192.168.0.219:30806)")
        return
    end

    self.pollInterval = tonumber(self:getVariable("pollInterval")) or 30
    self._timers = {}
    self.sensorMap = {}  -- sensorKey -> child device reference

    -- One client, reused for every poll. A client created per-request and left
    -- unreferenced is eligible for GC before its async response lands, which
    -- cancels the in-flight request — reuse avoids that failure mode entirely.
    self.http = net.HTTPClient()

    self:initChildDevices({
        ["com.fibaro.multilevelSensor"] = FWB_WeatherSensorClass,
    })

    self:_rebuildSensorMap()
    self:_ensureChildren()
    self:_startPollLoop()
end

function QuickApp:_rebuildSensorMap()
    self.sensorMap = {}
    for _, child in pairs(self.childDevices) do
        local sensorKey = child:getVariable("sensorKey")
        if sensorKey and sensorKey ~= "" then
            self.sensorMap[sensorKey] = child
        end
    end
    self:debug("Sensor map rebuilt: " .. self:_countTable(self.sensorMap) .. " sensor(s)")
end

function QuickApp:_ensureChildren()
    local created = 0
    for _, def in ipairs(SENSOR_DEFS) do
        if not self.sensorMap[def.key] then
            local child = self:_safeCreateChild({
                name      = def.name,
                type      = "com.fibaro.multilevelSensor",
                className = "FWB_WeatherSensor",
            }, FWB_WeatherSensorClass)
            if child then
                child:setVariable("sensorKey", def.key)
                child:setVariable("sensorUnit", def.unit)
                self.sensorMap[def.key] = child
                created = created + 1
                self:debug("Created child '" .. def.name .. "' (HC3 " .. child.id .. ")")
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

function QuickApp:_startPollLoop()
    self:_cancelTimer("pollLoop")
    self:_pollWeather()
end

function QuickApp:_pollWeather()
    local url = self.weathrBridgeUrl .. "/api/weather/latest"
    self.http:request(url, {
        options = {
            method  = "GET",
            timeout = 10000,
        },
        success = function(resp)
            if resp.status == 200 then
                local ok, data = pcall(json.decode, resp.data)
                if ok and data and data.status == "ok" then
                    self:_updateSensors(data)
                else
                    self:trace("Weather Bridge: failed to parse response")
                end
            elseif resp.status == 503 then
                self:trace("Weather Bridge: waiting for data")
            else
                self:trace("Weather Bridge: HTTP " .. resp.status)
            end
        end,
        error = function(err)
            self:trace("Weather Bridge poll error: " .. tostring(err))
        end,
    })
    self._timers["pollLoop"] = fibaro.setTimeout(self.pollInterval * 1000, function()
        self:_pollWeather()
    end)
end

function QuickApp:_updateSensors(data)
    for _, def in ipairs(SENSOR_DEFS) do
        local child = self.sensorMap[def.key]
        local value = data[def.key]
        if child and value ~= nil then
            if def.convert then value = def.convert(value) end
            child:updateProperty("value", value)
            child:updateProperty("unit", def.unit)
            if def.logLabels then
                child:updateProperty("log", def.logLabels[value + 1] or string.format(def.format, value))
            else
                child:updateProperty("log", string.format(def.format, value))
            end
        end
    end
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
