# HC3 devices - types, properties, actions

Everything here is a strong default, not a guarantee. The device object on the gateway
is authoritative:

```lua
local d = api.get("/devices/1234")
json.encode(d.actions)      -- exact action names + arg counts this device accepts
json.encode(d.properties)   -- exact readable properties
d.type, d.baseType, d.interfaces
```

`GET /api/devices/hierarchy` returns the full type tree for the running firmware.

## Contents

- [Device object schema](#device-object-schema)
- [Universal properties](#universal-properties)
- [Interfaces](#interfaces)
- [Type reference](#type-reference)
- [Roller shutters and blinds](#roller-shutters-and-blinds)
- [Scene controllers](#scene-controllers)
- [Device filters](#device-filters)
- [Group actions](#group-actions)

## Device object schema

```lua
{
  id = 1234,
  name = "Terrace blind left",
  roomID = 219,
  view = { ... },
  type = "com.fibaro.rollerShutter",
  baseType = "com.fibaro.deviceController",
  enabled = true,
  visible = true,
  isPlugin = false,                       -- true for QuickApps
  parentId = 1230,
  viewXml = false,
  hasUIView = true,
  configXml = false,
  interfaces = { "deviceGrouping", "energy", "power", "zwave", "zwaveMultiChannelAssociation" },
  properties = { ... },
  actions = { open = 0, close = 0, stop = 0, setValue = 1, setValue2 = 1 },
  created = 1690000000, modified = 1690000000, sortOrder = 12,
}
```

`actions` maps action name -> argument count. `fibaro.call(id, name, ...)` must match.

## Universal properties

Present on most physical devices:

| Property | Meaning |
|---|---|
| `value` | primary state - boolean for switches/sensors, 0-99/100 for level devices, number for meters |
| `value2` | secondary state (slat position, second channel) |
| `state` | boolean or textual state on some types |
| `dead` | device is unreachable |
| `deadReason` | why |
| `batteryLevel` | 0-100, on `battery` interface devices |
| `power` | instantaneous W, on `power` interface |
| `energy` | cumulative kWh, on `energy` interface |
| `log`, `logTemp` | free-form status shown in UI |
| `deviceIcon`, `userDescription` | cosmetic |
| `parameters` | Z-Wave configuration parameters |
| `deviceControlType` | numeric role code (lighting, blind, gate, ...) - drives which UI/actions appear |
| `quickAppVariables` | QuickApps only |

Timestamps: `fibaro.get(id, "value")` returns `value, lastModified` - useful for
"has this sensor updated recently" checks.

## Interfaces

Interfaces are capability tags used for filtering and for enabling behaviours:
`light`, `battery`, `energy`, `power`, `levelChange`, `zwave`, `zwaveMultiChannelAssociation`,
`deviceGrouping`, `nice`, `favoritePosition`, `polling`, `security`, `humidity`,
`temperature`, `co`, `smoke`, `flood`, `motion`, `door`, `window`.

```lua
local lights = api.get("/devices?interface=light&enabled=true") or {}
```

`self:addInterfaces({...})` adds them to a QuickApp - e.g. adding `energy` and `power`
makes the gateway's energy panel track your QuickApp.

## Type reference

| Type | Typical actions | Key properties |
|---|---|---|
| `com.fibaro.binarySwitch` | `turnOn`, `turnOff`, `toggle` | `value` (bool), `state` |
| `com.fibaro.multilevelSwitch` | `turnOn`, `turnOff`, `setValue(0-99)`, `startLevelIncrease`, `startLevelDecrease`, `stopLevelChange` | `value` (0-99) |
| `com.fibaro.rollerShutter` | `open`, `close`, `stop`, `setValue(0-99)`, `setValue2`, `rotateSlatsUp`, `rotateSlatsDown`, `stopSlats` | `value`, `value2`, `state` |
| `com.fibaro.colorController` | `setColor(r,g,b,w)`, `setColorComponents`, `setValue`, `turnOn`, `turnOff` | `color`, `currentProgram`, `lastColorSet` |
| `com.fibaro.binarySensor` | - | `value` (bool) |
| `com.fibaro.motionSensor` | - | `value` (bool) |
| `com.fibaro.doorSensor` / `windowSensor` | - | `value` (bool = open) |
| `com.fibaro.floodSensor` / `smokeSensor` / `coDetector` | - | `value` (bool) |
| `com.fibaro.multilevelSensor` | - | `value` (number), `unit` |
| `com.fibaro.temperatureSensor` | - | `value` (deg), `unit` |
| `com.fibaro.humiditySensor` | - | `value` (%) |
| `com.fibaro.lightSensor` | - | `value` (lux) |
| `com.fibaro.energyMeter` / `com.fibaro.electricMeter` | `reset` | `energy`, `power` |
| `com.fibaro.doorLock` | `secure`, `unsecure` | `secured` |
| `com.fibaro.hvacSystem` | `setThermostatMode`, `setHeatingThermostatSetpoint`, `setCoolingThermostatSetpoint` | `thermostatMode`, `heatingThermostatSetpoint`, `supportedThermostatModes` |
| `com.fibaro.setpoint` / `com.fibaro.thermostatDanfoss` | `setHeatingThermostatSetpoint`, `setTargetLevel` | `heatingThermostatSetpoint`, `value` |
| `com.fibaro.remoteController` | - | `centralSceneEvent`, `sceneActivation` |
| `com.fibaro.remoteSwitch` | `turnOn`, `turnOff` | `value` |
| `com.fibaro.player` | `play`, `pause`, `stop`, `setVolume`, `next`, `prev` | `volume`, `state` |
| `com.fibaro.genericDevice` | user-defined | user-defined |
| `com.fibaro.deviceController` | container base type | - |

Common cross-type actions available on many devices: `setInterval`, `reconfigure`,
`updateProperty`, `wakeUpDeadDevice`, `meterReset`, `retryConfiguration`,
`setFavoritePosition`, `startLevelIncrease` / `startLevelDecrease` / `stopLevelChange`.

Never assume; check `d.actions`.

## Roller shutters and blinds

The most role-dependent type, and the one where wrong assumptions cause hardware to
run to the wrong end stop.

**Actions**

```lua
fibaro.call(id, "open")             -- full travel to open
fibaro.call(id, "close")            -- full travel to close
fibaro.call(id, "stop")             -- halt immediately
fibaro.call(id, "setValue", 40)     -- go to a position, only if positioning is supported
fibaro.call(id, "setValue2", 50)    -- slat/lamella angle on venetian blinds
fibaro.call(id, "rotateSlatsUp")
fibaro.call(id, "rotateSlatsDown")
fibaro.call(id, "stopSlats")
```

**Properties**

`value` = position, `value2` = slat angle, `state` = movement/logical state,
plus `power`, `energy`, `dead`, `deviceControlType`.

**The polarity trap.** Positional shutters follow the Z-Wave multilevel convention -
0 is one extreme, 99/100 the other - but which extreme reads as 0 depends on the
device's role, its calibration, and whether the operating mode is inverted in the
Z-Wave parameters. Uncalibrated shutters frequently report `0` at both ends, which is
the classic symptom in the Fibaro forums. Do not hardcode a direction from
documentation. Determine it once, empirically:

```lua
-- move the blind by hand/app to each end and read it
print(fibaro.getValue(id, "value"))
```

Then record the convention in a comment or a QuickApp variable, and write helpers
(`isClosed(id)`, `setClosedPercent(id, pct)`) so the convention lives in exactly one place.

**Roles.** The device's role (blind, blind with positioning, venetian blind, awning,
gate, garage door) changes which of the actions above exist. A gate-role device may
expose only `open`/`close`/`stop`. Check `d.actions` after any role change.

**Motion is slow.** A full travel is typically 15-40 s. Code that issues `close` and
then immediately reads `value` will read the old position. Either poll until `value`
stabilises, or drive the logic from a device trigger scene rather than a synchronous
read.

**Custom hardware.** If a QuickApp fronts your own controller board, declare it as
`com.fibaro.rollerShutter`, implement `open`/`close`/`stop`/`setValue`, and mirror the
real position into `value` via `self:updateProperty`. Then everything in the system -
scenes, app, Alexa/Google integration, the shutter widget - works without special
cases. Pick a polarity, and match whatever the user's existing Fibaro shutters use so
mixed scenes stay coherent.

## Scene controllers

Two mechanisms, depending on device generation:

- `centralSceneEvent` - a table property: `{ keyId = <n>, keyAttribute = "Pressed" |
  "Released" | "HeldDown" | "Pressed2" | "Pressed3" }`. Modern Keyfob, The Button,
  Walli, Dimmer 2 double-click.
- `sceneActivation` - a plain number encoding button and gesture per the device's
  manual. Older modules.

Both are read as device triggers in scenes. See `scenes.md#sourcetrigger`.

## Device filters

`fibaro.getDevicesID(filter)` accepts a filter table; the same grammar drives
`POST /api/devices/filter`.

```lua
local ids = fibaro.getDevicesID({
  filters = {
    { filter = "baseType",   value = { "com.fibaro.actor" } },
    { filter = "interface",  value = { "light" } },
    { filter = "roomID",     value = { 219 } },
    { filter = "enabled",    value = { true } },
  },
  attributes = { main = false },
})
```

Common filter keys: `deviceID`, `parentId`, `type`, `baseType`, `roomID`, `sectionID`,
`interface`, `enabled`, `visible`, `isPlugin`, `hasProperty`, `propertyEquals`.

Query-string form works too and is often simpler:

```lua
api.get("/devices?type=com.fibaro.rollerShutter&enabled=true")
api.get("/devices?interface=light&enabled=true")
api.get("/devices?roomID=219")
api.get("/devices?parentId=1230")          -- children of a QuickApp
```

Room and section metadata for grouping logic:

```lua
local rooms, sections = {}, {}
for _, r in ipairs(api.get("/rooms")     or {}) do rooms[r.id]    = r end
for _, s in ipairs(api.get("/sections") or {}) do sections[s.id] = s end
-- rooms[dev.roomID].sectionID -> sections[...].name
```

This is how you write scenes that address "all blinds on the terrace" without
hardcoding ids.

## Group actions

```lua
local acted = fibaro.callGroupAction("turnOff", {
  filters = { { filter = "interface", value = { "light" } } }
})
```

Returns the list of device ids the action was sent to. Faster and less chatty on the
Z-Wave mesh than looping `fibaro.call`, but it gives no per-device result.
