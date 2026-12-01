# HC3 QuickApps

## Contents

- [What a QuickApp is](#what-a-quickapp-is)
- [Lifecycle](#lifecycle)
- [The self API](#the-self-api)
- [Properties vs view](#properties-vs-view)
- [QuickApp variables](#quickapp-variables)
- [Handling device actions](#handling-device-actions)
- [UI elements and callbacks](#ui-elements-and-callbacks)
- [Timers](#timers)
- [HTTP client](#http-client)
- [TCP and UDP sockets](#tcp-and-udp-sockets)
- [WebSocket client](#websocket-client)
- [MQTT client](#mqtt-client)
- [Child devices](#child-devices)
- [Classes](#classes)
- [Multi-file QuickApps and offline development](#multi-file-quickapps-and-offline-development)

## What a QuickApp is

A QuickApp is a **device** on the gateway backed by Lua. It has a device id, a type
(`com.fibaro.binarySwitch`, `com.fibaro.rollerShutter`, ...), properties, a UI, and a
long-lived Lua process. Other scenes and QuickApps interact with it exactly as they
would a Z-Wave device: `fibaro.call(qaId, "turnOn")`.

Choose the QuickApp's type to match the behaviour you want in the UI and in scenes.
A blind controller should be `com.fibaro.rollerShutter` so the app shows shutter
controls and scenes can use `open`/`close`/`setValue`.

QuickApps, not scenes, are the right home for: persistent connections, polling loops,
integrations with external hardware, and anything that must survive independently of a
trigger.

## Lifecycle

```lua
function QuickApp:onInit()
  self:debug("starting", self.name, self.id, self.type)
  self.ip = self:getVariable("ip")
  self:loop()
end
```

`onInit` runs when the QuickApp starts (gateway boot, save, or manual restart). There is
no `onStop`. A crash inside `onInit` leaves the QuickApp dead until restarted, so wrap
risky startup work in `pcall`.

Restart from outside: `api.post("/plugins/restart", { deviceId = <id> })`.

## The self API

```lua
self.id            -- device id
self.name          -- device name
self.type          -- device type string
self.properties    -- current property table
self.childDevices  -- id -> QuickAppChild instance (after initChildDevices)

self:debug(...) / self:trace(...) / self:warning(...) / self:error(...)
-- self: methods take no tag - HC3 auto-attributes the log line to self.id. If you instead
-- call the free function fibaro.debug(tag, ...) from inside a QuickApp, tag must be
-- "QUICKAPP###" (### = self.id) for the web Console to display/filter it correctly -
-- see the tag-format gotcha in SKILL.md.

self:updateProperty(name, value)          -- write a device property (visible to scenes)
self:updateView(elementId, prop, value)   -- update the UI only

self:getVariable(name)                    -- QuickApp variable, "" if missing
self:setVariable(name, value)             -- creates it if missing

self:setName(name)
self:setEnabled(bool)
self:setVisible(bool)
self:addInterfaces({ "battery", "energy" })

self:callAction(actionName, ...)          -- invoke one of your own action methods
self:createChildDevice(props, ClassName)
self:removeChildDevice(id)
self:initChildDevices({ ["com.fibaro.binarySwitch"] = MySwitch })
```

## Properties vs view

These are different layers and both are usually needed:

- `self:updateProperty("value", 42)` changes the **device state**. Scenes see it,
  it triggers scene conditions, it appears in `api.get("/devices/<id>")`.
- `self:updateView("label1", "text", "42 W")` changes only the **UI** and is not visible
  to automation.

Updating a property to an unchanged value is a no-op on the event bus, so scenes will
not re-trigger; that is usually what you want.

## QuickApp variables

Editable in the UI (device -> Variables), readable in code. This is where credentials,
IP addresses, poll intervals, and paired device identifiers belong - never hardcode them.

```lua
local ip = self:getVariable("ip")
if ip == "" then
  self:setVariable("ip", "192.168.1.50")
  self:warning("ip not set, defaulting")
end
```

Read another QuickApp's variables from a scene:

```lua
local dev = api.get("/devices/43")
for _, v in ipairs(dev.properties.quickAppVariables or {}) do
  if v.name == "token" then token = v.value end
end
```

## Handling device actions

When something calls `fibaro.call(qaId, "turnOn")`, the gateway dispatches to the
method of the same name on your QuickApp. Implement the actions your device type
declares:

```lua
function QuickApp:turnOn()  self:updateProperty("value", true)  end
function QuickApp:turnOff() self:updateProperty("value", false) end

-- roller shutter type
function QuickApp:open()            self:sendCommand("up")   end
function QuickApp:close()           self:sendCommand("down") end
function QuickApp:stop()            self:sendCommand("stop") end
function QuickApp:setValue(value)   self:sendPosition(tonumber(value)) end
```

Arguments arrive as they were passed; they may be strings. `tonumber` them.

Your QuickApp is responsible for reflecting reality back into properties - the gateway
does not infer state from the fact that an action was called.

## UI elements and callbacks

UI is defined in the device's UI editor (buttons, labels, sliders, select, multi-select,
switch). Each element has an ID; a Lua function with that name receives its events.

```lua
function QuickApp:myButton()            -- button press
  self:debug("pressed")
end

function QuickApp:mySlider(event)       -- slider
  local v = tonumber(event.values[1])
  self:updateProperty("value", v)
end

function QuickApp:mySelect(event)
  local choice = event.values[1]
end
```

Update elements at runtime:

```lua
self:updateView("label1", "text", "Position: 40%")
self:updateView("slider1", "value", "40")
self:updateView("button1", "text", "Stop")
```

## Timers

QuickApps have the JS-style timer set:

```lua
local ref = setTimeout(function() ... end, 5000)
clearTimeout(ref)

local iv = setInterval(function() ... end, 60000)
clearInterval(iv)
```

`fibaro.setTimeout`/`fibaro.clearTimeout` (the scene-style timer functions) also work
in QuickApps — `fibaro.*` is shared across both runtimes — and are used this way in
production QuickApps observed in the wild. Either family is fine; don't assume a
QuickApp using `fibaro.setTimeout` is a bug.

The idiomatic polling loop is a self-rescheduling timeout, which cannot overlap:

```lua
function QuickApp:loop()
  self:poll()
  self.timer = setTimeout(function() self:loop() end, self.interval)
end
```

There is no blocking sleep. Structure everything as callbacks.

## HTTP client

```lua
self.http = net.HTTPClient({ timeout = 5000 })

self.http:request(url, {
  options = {
    method  = "POST",
    headers = { ["Content-Type"] = "application/json",
                ["Authorization"] = "Bearer " .. token },
    data    = json.encode(payload),
    timeout = 5000,
    checkCertificate = false,       -- for self-signed local devices
  },
  success = function(response)
    -- response.status, response.data, response.headers
    if response.status == 200 then
      local body = json.decode(response.data)
    end
  end,
  error = function(message)
    self:error("http failed:", message)
  end,
})
```

Notes: create one client and reuse it; a client dropped by the garbage collector can
cancel its in-flight request. `success` fires for any HTTP response including 4xx/5xx -
check `response.status` yourself. `error` is for transport failures only.

## TCP and UDP sockets

```lua
local sock = net.TCPSocket({ timeout = 3000 })
sock:connect(ip, port, {
  success = function()
    sock:write("PING\n", {
      success = function()
        sock:readUntil("\n", {
          success = function(data) self:debug(data) end,
          error   = function(err) self:error(err) end,
        })
      end,
      error = function(err) self:error(err) end,
    })
  end,
  error = function(err) self:error(err) end,
})
-- also: sock:read({success,error}), sock:close()
```

```lua
local udp = net.UDPSocket({ broadcast = true, timeout = 2000 })
udp:sendTo("DISCOVER", "255.255.255.255", 6000, {
  success = function() end,
  error   = function(err) end,
})
udp:bind("0.0.0.0", 6000)
udp:receive({ success = function(data, ip, port) end, error = function(err) end })
udp:close()
```

UDP broadcast plus a small text protocol is a practical way to talk to an ESP32 on the
same LAN when you do not want to run an HTTP server on the microcontroller.

## WebSocket client

Available on firmware 5.041+.

```lua
self.sock = net.WebSocketClient()          -- net.WebSocketClientTls() for wss://
self.sock:addEventListener("connected",    function() self:debug("connected") end)
self.sock:addEventListener("disconnected", function() self:reconnect() end)
self.sock:addEventListener("error",        function(err) self:error(err) end)
self.sock:addEventListener("dataReceived", function(data) self:handle(data) end)
self.sock:connect("ws://192.168.1.50:81/ws")
self.sock:send("hello")
self.sock:isOpen()
self.sock:close()
```

Always implement reconnect-with-backoff on `disconnected`; the gateway will not do it.

## MQTT client

```lua
self.client = mqtt.Client.connect("mqtt://192.168.1.10:1883", {
  clientId  = "HC3-" .. self.id,
  username  = self:getVariable("user"),
  password  = self:getVariable("pass"),
  cleanSession = true,
  keepAlivePeriod = 60,
  lastWill = { topic = "hc3/status", payload = "offline", qos = 1, retain = true },
})

self.client:addEventListener("connected", function()
  self.client:subscribe("blinds/+/state", { qos = 1 })
  self.client:publish("hc3/status", "online", { qos = 1, retain = true })
end)
self.client:addEventListener("message", function(event)
  -- event.topic, event.payload
end)
self.client:addEventListener("closed", function() end)
self.client:addEventListener("error",  function(event) end)
self.client:disconnect()
```

MQTT is the lowest-friction transport for custom hardware: the ESP32 publishes state,
the QuickApp mirrors it into device properties, and scenes react normally.

## Child devices

A parent QuickApp can own typed children - the right pattern when one controller drives
several physical outputs (three blind motors on one board = one QuickApp, three
`com.fibaro.rollerShutter` children).

```lua
class 'BlindChild' (QuickAppChild)

function BlindChild:__init(device)
  QuickAppChild.__init(self, device)
end

function BlindChild:open()  self.parent:send(self.id, "up")   end
function BlindChild:close() self.parent:send(self.id, "down") end
function BlindChild:stop()  self.parent:send(self.id, "stop") end
function BlindChild:setValue(v) self.parent:send(self.id, "pos", tonumber(v)) end

function QuickApp:onInit()
  self:initChildDevices({ ["com.fibaro.rollerShutter"] = BlindChild })
  if next(self.childDevices) == nil then
    for i = 1, 3 do
      self:createChildDevice({
        name = "Terrace blind " .. i,
        type = "com.fibaro.rollerShutter",
        initialProperties = {},
        initialInterfaces = {},
      }, BlindChild)
    end
  end
end
```

Points that bite:

- `initChildDevices` must run in `onInit` and maps type -> class. A type with no mapping
  falls back to the plain `QuickAppChild` class.
- `self` inside a child method is the child, not the parent. Reach the parent via
  `self.parent`.
- Children persist on the gateway. Track which physical output each child maps to by
  storing an identifier in the child's variables, then reconcile on startup instead of
  blindly creating duplicates.
- Remove with `self:removeChildDevice(id)`.

## Classes

QuickApps ship a small class system:

```lua
class 'MyThing'
function MyThing:__init(a) self.a = a end

class 'MySubThing' (MyThing)
function MySubThing:__init(a, b) MyThing.__init(self, a); self.b = b end
```

`property(getter, setter)` is available for computed fields.

## Multi-file QuickApps and offline development

A QuickApp can contain several Lua files; they share one global environment and load in
listed order, with `main` last. Split large integrations into e.g. `protocol.lua`,
`children.lua`, `main.lua`.

For editing outside the browser, community tooling (hc3emu / fibemu / plua by Jan
Gabrielsson, plus the older TQAE) emulates the QuickApp runtime and can deploy over the
REST API. Files and metadata live under `/api/quickApp/{id}/files` and
`/api/devices/{id}` - see `rest-api.md`. If the user asks for a local dev loop,
recommend one of these rather than hand-rolling a deploy script.
