--[[
    FibaroMQTTBridge — QuickApp for Fibaro HC3
    Publishes device property changes and system state to an MQTT broker.

    Topics:
      fibaro/devices/{deviceId}/properties/{propertyName}
      fibaro/system/profile
      fibaro/system/variables/{name}
      fibaro/system/scenes/{sceneId}
      fibaro/status/heartbeat

    Install: Create a QuickApp (type: Generic Device), paste this code.
    Configure variables in QuickApp settings:
      - mqttBroker: IP/hostname of MQTT broker
      - mqttPort: Broker port (default 1884)
      - mqttUser: MQTT username
      - mqttPassword: MQTT password
--]]

-- Device types we publish
local SUPPORTED_TYPES = {
    -- Z-Wave sensors
    ["com.fibaro.temperatureSensor"] = true,
    ["com.fibaro.humiditySensor"] = true,
    ["com.fibaro.FGMS001"] = true,          -- motion sensor v1
    ["com.fibaro.FGMS001v2"] = true,        -- motion sensor v2
    ["com.fibaro.lightSensor"] = true,
    ["com.fibaro.multilevelSensor"] = true,
    -- Switches
    ["com.fibaro.multilevelSwitch"] = true,
    -- HVAC / Thermostats
    ["com.fibaro.hvacSystem"] = true,
    ["com.fibaro.hvacSystemAuto"] = true,
    ["com.fibaro.hvacSystemHeat"] = true,
    ["com.fibaro.hvacSystemCool"] = true,
    ["com.fibaro.thermostat"] = true,
    ["com.fibaro.thermostatDanfoss"] = true,
    -- Opening sensors (door/window)
    ["com.fibaro.doorSensor"] = true,
    ["com.fibaro.windowSensor"] = true,
    ["com.fibaro.FGDW002"] = true,          -- Door/Window Sensor 2
    -- Leak detector
    ["com.fibaro.floodSensor"] = true,
    ["com.fibaro.FGFS101"] = true,          -- Flood Sensor
    -- Philips Hue (child devices under HC3 Hue bridge plugin)
    ["com.fibaro.philipsHueLight"] = true,
    ["com.fibaro.colorController"] = true,
    ["com.fibaro.FGD212"] = true,           -- Hue dimmer mapped type
    -- Sonos
    ["com.fibaro.sonosPlayer"] = true,
    -- Energy / Smart plugs
    ["com.fibaro.FGWP102"] = true,          -- Smart socket (Z-Wave)
    ["com.fibaro.binarySwitch"] = true,     -- Relay switch (covers Zigbee smart plugs, e.g. iPlug)
    ["com.fibaro.relaySwitch"] = true,      -- Relay switch (alternate type string for some Zigbee devices)
    ["com.fibaro.electricMeter"] = true,    -- Electric meter child device (AMP / VOLT meters)
}

-- Device name prefixes to exclude from MQTT publishing.
-- Used to prevent duplicate ingestion of devices already handled
-- by a dedicated data path (e.g. WS90 via Zigbee2MQTT).
local EXCLUDED_DEVICE_PREFIXES = {
    ["WS90"] = true,
    ["LLM"] = true,   -- FibaroLlmInsightsBridge virtual children
}

-- Properties we track
local TRACKED_PROPERTIES = {
    value = true,
    dead = true,
    batteryLevel = true,
    -- Opening / leak sensors
    tamper = true,
    -- Philips Hue
    brightness = true,
    color = true,
    state = true,
    -- Sonos
    volume = true,
    mute = true,
    currentTrack = true,
    -- Thermostat / HVAC (Tado, Danfoss, etc.)
    heatingThermostatSetpoint = true,
    coolingThermostatSetpoint = true,
    thermostatMode = true,
    thermostatOperatingState = true,
    thermostatFanMode = true,
    thermostatSetpoint = true,
    -- Smart plugs / energy monitors
    power = true,
    energy = true,
}

function QuickApp:onInit()
    self:debug("FibaroMQTTBridge initializing...")

    -- Config from QuickApp variables
    self.mqttBroker = self:getVariable("mqttBroker") or "192.168.1.100"
    self.mqttPort = tonumber(self:getVariable("mqttPort")) or 1884
    self.mqttUser = self:getVariable("mqttUser") or ""
    self.mqttPassword = self:getVariable("mqttPassword") or ""

    -- Device metadata cache
    self.deviceCache = {}
    self.cacheExpiry = 300  -- 5 minutes

    -- Reconnect state
    self.reconnectDelay = 1
    self.maxReconnectDelay = 60
    self.connected = false

    -- System state tracking
    self.lastProfile = nil
    self.lastVariables = {}
    self.lastScenes = {}

    -- Load device cache
    self:refreshDeviceCache()

    -- Subscribe to device events (must happen in sync init context, not inside a network callback)
    self:subscribeToEvents()

    -- Start system state poller (profiles, variables, scenes)
    self:startSystemPoller()

    -- Connect to broker
    self:connectMQTT()
end

function QuickApp:refreshDeviceCache()
    local devices = api.get("/devices")
    if not devices then
        self:error("Failed to fetch device list from HC3 API")
        return
    end

    self.deviceCache = {}
    local count = 0
    for _, device in ipairs(devices) do
        if SUPPORTED_TYPES[device.type] then
            -- Skip excluded device name prefixes
            local excluded = false
            if device.name then
                for prefix in pairs(EXCLUDED_DEVICE_PREFIXES) do
                    if device.name:sub(1, #prefix) == prefix then
                        excluded = true
                        break
                    end
                end
            end
            if not excluded then
                local roomName = nil
                if device.roomID and device.roomID > 0 then
                    local room = api.get("/rooms/" .. device.roomID)
                    if room then
                        roomName = room.name
                    end
                end
                self.deviceCache[device.id] = {
                    deviceName = device.name,
                    deviceType = device.type,
                    roomId = device.roomID,
                    roomName = roomName,
                    cachedAt = os.time(),
                }
                count = count + 1
            end
        end
    end
    self:debug("Device cache refreshed: " .. count .. " devices")

    -- Schedule next refresh
    self:cancelAllTimers("cacheRefresh")
    self:addTimer("cacheRefresh", self.cacheExpiry * 1000, function()
        self:refreshDeviceCache()
    end)
end

function QuickApp:cancelAllTimers(tag)
    -- HC3 QuickApp timer management
    if self._timers and self._timers[tag] then
        fibaro.clearTimeout(self._timers[tag])
    end
end

function QuickApp:addTimer(tag, ms, callback)
    if not self._timers then self._timers = {} end
    self._timers[tag] = fibaro.setTimeout(ms, function()
        callback()
    end)
end

function QuickApp:getDeviceInfo(deviceId)
    local info = self.deviceCache[deviceId]
    if info and (os.time() - info.cachedAt) < self.cacheExpiry then
        return info
    end

    -- Cache miss or stale — fetch single device
    local device = api.get("/devices/" .. deviceId)
    if not device or not SUPPORTED_TYPES[device.type] then
        return nil
    end

    -- Skip devices whose name starts with an excluded prefix
    if device.name then
        for prefix in pairs(EXCLUDED_DEVICE_PREFIXES) do
            if device.name:sub(1, #prefix) == prefix then
                return nil
            end
        end
    end

    local roomName = nil
    if device.roomID and device.roomID > 0 then
        local room = api.get("/rooms/" .. device.roomID)
        if room then roomName = room.name end
    end

    local info = {
        deviceName = device.name,
        deviceType = device.type,
        roomId = device.roomID,
        roomName = roomName,
        cachedAt = os.time(),
    }
    self.deviceCache[deviceId] = info
    return info
end

function QuickApp:connectMQTT()
    self:debug("Connecting to MQTT: " .. self.mqttBroker .. ":" .. self.mqttPort)

    self.reconnectPending = false
    local client = mqtt.Client.connect(
        self.mqttBroker,
        {
            port = self.mqttPort,
            username = self.mqttUser,
            password = self.mqttPassword,
            clientId = "fibaro-hc3-" .. tostring(plugin.mainDeviceId),
            -- HC3's option is keepAlivePeriod; the old `keepAlive` key was silently
            -- ignored, so the broker saw k0 and a dead link was never detected
            -- (2026-10-20: 5 days publishing into a zombie socket).
            keepAlivePeriod = 60,
            lastWill = {
                topic = "fibaro/status/connection",
                payload = '{"status":"offline"}',
                qos = 1,
                retain = true,
            },
        }
    )
    self.mqtt = client

    -- Events from a client we have since abandoned (watchdog, reconnect) must not
    -- touch the current connection's state or schedule a second reconnect.
    client:addEventListener("connected", function(event)
        if client ~= self.mqtt then return end
        self:onMQTTConnected(event)
    end)

    client:addEventListener("closed", function(event)
        if client ~= self.mqtt then return end
        self:onMQTTDisconnected(event)
    end)

    client:addEventListener("error", function(event)
        if client ~= self.mqtt then return end
        self:error("MQTT error: " .. tostring(event.error))
        self:scheduleReconnect()
    end)

    client:addEventListener("published", function(event)
        if client ~= self.mqtt then return end
        self:onMQTTPublished(event)
    end)
end

function QuickApp:onMQTTConnected(event)
    self:debug("MQTT connected: " .. tostring(event))
    self.connected = true
    self.reconnectDelay = 1
    -- PUBACK watchdog state, per connection (see startHeartbeat)
    self.pubackSeen = false
    self.heartbeatPending = false

    -- Publish online status
    self.mqtt:publish("fibaro/status/connection", '{"status":"online"}', { qos = 1, retain = true })

    -- Start heartbeat
    self:startHeartbeat()
end

function QuickApp:onMQTTDisconnected(event)
    self:warning("MQTT disconnected" .. tostring(event))
    self.connected = false
    self:scheduleReconnect()
end

function QuickApp:onMQTTPublished(event)
    -- Only QoS 1 publishes (online status, heartbeat) are acknowledged.
    if not self.pubackSeen then
        self:debug("PUBACK received, heartbeat watchdog armed")
    end
    self.pubackSeen = true
    self.heartbeatPending = false
end

function QuickApp:abandonConnection(reason)
    self:warning("MQTT connection presumed dead (" .. reason .. "), reconnecting")
    self.connected = false
    local old = self.mqtt
    self.mqtt = nil  -- detaches the old client's listeners before disconnect() can fire "closed"
    pcall(function() old:disconnect() end)
    self:scheduleReconnect()
end

function QuickApp:scheduleReconnect()
    -- "error" and "closed" can both fire for one failure; one reconnect is enough.
    if self.reconnectPending then return end
    self.reconnectPending = true
    self:debug("Reconnecting in " .. self.reconnectDelay .. "s")
    fibaro.setTimeout(self.reconnectDelay * 1000, function()
        self.reconnectDelay = math.min(self.reconnectDelay * 2, self.maxReconnectDelay)
        self:connectMQTT()
    end)
end

function QuickApp:subscribeToEvents()
    -- HC3 QuickApps cannot subscribe to system-wide device property events.
    -- Poll all devices in one batch request and publish on detected value changes.
    self.pollInterval = tonumber(self:getVariable("pollInterval")) or 30
    self.lastValues = {}
    self:debug("Starting property poller (interval=" .. self.pollInterval .. "s)")
    fibaro.setTimeout(self.pollInterval * 1000, function()
        self:pollDevices()
    end)
end

function QuickApp:pollDevices()
    if self.connected then
        local devices = api.get("/devices")
        if devices then
            for _, device in ipairs(devices) do
                if self.deviceCache[device.id] and device.properties then
                    for propName in pairs(TRACKED_PROPERTIES) do
                        local val = device.properties[propName]
                        if val ~= nil then
                            local key = tostring(device.id) .. ":" .. propName
                            local prev = self.lastValues[key]
                            if prev == nil then
                                -- first poll: record baseline without publishing
                                self.lastValues[key] = tostring(val)
                            elseif prev ~= tostring(val) then
                                self.lastValues[key] = tostring(val)
                                self:onDevicePropertyUpdated({
                                    data = {id = device.id, property = propName, newValue = val}
                                })
                            end
                        end
                    end
                end
            end
        end
    end
    fibaro.setTimeout(self.pollInterval * 1000, function()
        self:pollDevices()
    end)
end

function QuickApp:onDevicePropertyUpdated(event)
    self:debug("onDevicePropertyUpdated fired: data=" .. json.encode(event.data))

    if not self.connected then
        self:debug("onDevicePropertyUpdated: skipped (not connected)")
        return
    end

    local data = event.data
    local deviceId = data.id
    local propertyName = data.property

    self:debug("onDevicePropertyUpdated: deviceId=" .. tostring(deviceId) .. " property=" .. tostring(propertyName))

    if not TRACKED_PROPERTIES[propertyName] then
        self:debug("onDevicePropertyUpdated: filtered out (untracked property=" .. tostring(propertyName) .. ")")
        return
    end

    local info = self:getDeviceInfo(deviceId)
    if not info then
        self:debug("onDevicePropertyUpdated: filtered out (unknown/unsupported device " .. tostring(deviceId) .. ")")
        return
    end

    local value = data.newValue
    local unit = nil

    -- Determine unit based on device type and property
    if propertyName == "value" then
        if info.deviceType == "com.fibaro.temperatureSensor" then
            unit = "°C"
        elseif info.deviceType == "com.fibaro.humiditySensor" then
            unit = "%"
        elseif info.deviceType == "com.fibaro.lightSensor" then
            unit = "lux"
        elseif info.deviceType == "com.fibaro.electricMeter" then
            -- Distinguish AMP vs VOLT by device name since both share the same type
            local name = (info.deviceName or ""):lower()
            if name:find("amp") then
                unit = "A"
            elseif name:find("volt") then
                unit = "V"
            end
        end
    elseif propertyName == "brightness" then
        value = math.floor(value / 255 * 100 + 0.5)
        unit = "%"
    elseif propertyName == "batteryLevel" then
        unit = "%"
    elseif propertyName == "heatingThermostatSetpoint"
        or propertyName == "coolingThermostatSetpoint"
        or propertyName == "thermostatSetpoint" then
        unit = "°C"
    elseif propertyName == "power" then
        unit = "W"
    elseif propertyName == "energy" then
        unit = "kWh"
    end

    local payload = {
        deviceId = deviceId,
        deviceName = info.deviceName,
        deviceType = info.deviceType,
        property = propertyName,
        value = value,
        unit = unit,
        timestamp = os.date("!%Y-%m-%dT%H:%M:%SZ"),
        roomId = info.roomId,
        roomName = info.roomName,
    }

    local topic = "fibaro/devices/" .. deviceId .. "/properties/" .. propertyName
    local encoded = self:encodeJSON(payload)

    self:debug("Publishing to " .. topic)
    local ok, err = self.mqtt:publish(topic, encoded, { qos = 0 })
    if not ok then
        self:error("mqtt:publish failed for " .. topic .. ": " .. tostring(err))
    end
end

-- The heartbeat doubles as a liveness probe. HC3 cannot subscribe, so it cannot read
-- its own messages back, but a QoS 1 publish is answered by the broker with a PUBACK.
-- A heartbeat still unacknowledged when the next one is due means the socket is dead
-- even though no "closed" event arrived. The watchdog stays disarmed until this
-- connection has produced at least one PUBACK, so firmware that never emits
-- "published" degrades to the old behaviour instead of reconnecting every minute.
function QuickApp:startHeartbeat()
    local function heartbeat()
        self:debug("Heartbeat firing, connected=" .. tostring(self.connected))
        if self.connected then
            if self.heartbeatPending and self.pubackSeen then
                self:abandonConnection("heartbeat not acknowledged within 60s")
                return
            end
            local payload = {
                status = "alive",
                timestamp = os.date("!%Y-%m-%dT%H:%M:%SZ"),
                deviceCount = self:countCachedDevices(),
                quickAppId = plugin.mainDeviceId,
            }
            self.heartbeatPending = true
            local ok, err = self.mqtt:publish("fibaro/status/heartbeat", self:encodeJSON(payload), { qos = 1 })
            if not ok then
                self:error("mqtt:publish failed for heartbeat: " .. tostring(err))
            end
        end
        self:addTimer("heartbeat", 60000, heartbeat)
    end
    -- Called on every (re)connect: replace the loop rather than stacking another one.
    self:cancelAllTimers("heartbeat")
    self:addTimer("heartbeat", 60000, heartbeat)
end

function QuickApp:countCachedDevices()
    local count = 0
    for _ in pairs(self.deviceCache) do count = count + 1 end
    return count
end

function QuickApp:startSystemPoller()
    local interval = self.pollInterval * 1000
    local function poll()
        if self.connected then
            self:pollActiveProfile()
            self:pollGlobalVariables()
            self:pollScenes()
        end
        fibaro.setTimeout(interval, poll)
    end
    fibaro.setTimeout(interval, poll)
end

function QuickApp:pollActiveProfile()
    local result = api.get("/profiles")
    if not result then return end

    local activeId = result.activeProfile
    if activeId == self.lastProfile then return end

    self.lastProfile = activeId

    -- Find profile name
    local profileName = "Unknown"
    if result.profiles then
        for _, p in ipairs(result.profiles) do
            if p.id == activeId then
                profileName = p.name
                break
            end
        end
    end

    local payload = {
        profileId = activeId,
        profileName = profileName,
        timestamp = os.date("!%Y-%m-%dT%H:%M:%SZ"),
    }
    self.mqtt:publish("fibaro/system/profile",
        self:encodeJSON(payload), { qos = 1, retain = true })
    self:debug("Profile changed: " .. profileName)
end

function QuickApp:pollGlobalVariables()
    local vars = api.get("/globalVariables")
    if not vars then return end

    for _, v in ipairs(vars) do
        local prev = self.lastVariables[v.name]
        if prev ~= v.value then
            self.lastVariables[v.name] = v.value

            -- Skip first poll (baseline) if prev is nil
            if prev ~= nil then
                local payload = {
                    name = v.name,
                    value = v.value,
                    readOnly = v.readOnly,
                    timestamp = os.date("!%Y-%m-%dT%H:%M:%SZ"),
                }
                self.mqtt:publish(
                    "fibaro/system/variables/" .. v.name,
                    self:encodeJSON(payload), { qos = 0 })
            end
        end
    end
end

function QuickApp:pollScenes()
    local scenes = api.get("/scenes")
    if not scenes then return end

    for _, scene in ipairs(scenes) do
        local key = tostring(scene.id)
        local running = (scene.runningInstances or 0) > 0
        local prev = self.lastScenes[key]

        if prev == nil or prev ~= running then
            self.lastScenes[key] = running

            local payload = {
                sceneId = scene.id,
                sceneName = scene.name,
                running = running,
                runningInstances = scene.runningInstances or 0,
                enabled = scene.enabled,
                timestamp = os.date("!%Y-%m-%dT%H:%M:%SZ"),
            }
            self.mqtt:publish(
                "fibaro/system/scenes/" .. scene.id,
                self:encodeJSON(payload), { qos = 0 })
            self:debug("Scene " .. scene.name .. " running=" .. tostring(running))
        end
    end
end

function QuickApp:encodeJSON(tbl)
    -- Use HC3's built-in JSON encoder
    return json.encode(tbl)
end
