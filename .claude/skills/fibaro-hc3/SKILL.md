---
name: fibaro-hc3-lua
description: Reference and working rules for writing Lua for the FIBARO Home Center 3 / HC3 Lite / Yubii Home - scenes, QuickApps, device actions and properties, the fibaro/hub namespace, and the gateway REST API. Use this skill whenever the user mentions Fibaro, HC3, Home Center, Yubii, QuickApp, Lua scenes, Z-Wave device automation via a Fibaro hub, or asks for code containing fibaro.call, hub.call, api.get, sourceTrigger, QuickApp:onInit, or updateProperty - even if they do not name the platform explicitly. Also use it when integrating custom hardware (ESP32/Arduino/Raspberry Pi) with a Fibaro gateway over HTTP.
---

# FIBARO Home Center 3 - Lua development

HC3 runs Lua 5.3 in two separate sandboxes: **scenes** and **QuickApps**. They share
most of the `fibaro.*` API but differ in lifecycle, available libraries, and how code
is triggered. Getting that distinction wrong is the most common source of "why doesn't
this work" - check `references/scenes.md` or `references/quickapps.md` before writing.

## The one rule that beats any static reference

Device actions and properties are **not fixed per device type**. They depend on the
device's type *and* its configured role, the Z-Wave command classes it reports, and
the firmware. So before writing code against an unfamiliar device, read the device
object and use what it actually declares:

```lua
local d = api.get("/devices/1234")
print(json.encode(d.actions))     -- action name -> number of arguments
print(json.encode(d.properties))  -- every readable property and its current value
print(d.type, d.baseType, d.interfaces and json.encode(d.interfaces))
```

`d.actions` is authoritative for what `fibaro.call(1234, <action>, ...)` will accept.
When the user can reach their gateway, prefer this over guessing. The full type tree
is at `GET /api/devices/hierarchy`, and every gateway serves interactive Swagger docs
(Settings -> API documentation) that match its own firmware.

Treat the tables in `references/` as a fast, well-verified starting point - not as a
guarantee for a specific box.

## Namespaces

| Namespace | Where | Notes |
|---|---|---|
| `fibaro.*` | scenes + QuickApps | The portable choice. Always works. |
| `hub.*` | scenes | Newer alias for `fibaro.*` in scenes; identical functions. Fibaro's current scene docs use it. Not available in QuickApps. |
| `api.*` | scenes + QuickApps | Direct gateway REST access, runs with system rights, no auth needed. |
| `net.*`, `mqtt.*` | QuickApps (HTTP client also usable in scenes with care) | Outbound network. |
| `json.*` | both | `json.encode` / `json.decode`. |
| `self:*` | QuickApps | The QuickApp instance. |

Write `fibaro.*` unless the user's existing code uses `hub.*`; match their style.

## Core `fibaro.*` API (both runtimes unless noted)

```lua
-- devices
fibaro.call(id | {ids}, "actionName", ...)      -- fire an action, no return value
fibaro.get(id, "property")                       -- -> value, lastModifiedTimestamp
fibaro.getValue(id, "property")                  -- -> value only
fibaro.getType(id)                               -- -> "com.fibaro.rollerShutter"
fibaro.getName(id)
fibaro.getRoomID(id) / fibaro.getRoomName(roomId) / fibaro.getRoomNameByDeviceID(id)
fibaro.getSectionID(id)
fibaro.getAllDeviceIds()                         -- -> list of device objects
fibaro.getIds(devices)                           -- device objects -> id list
fibaro.getDevicesID(filter)                      -- filter table, see references/devices.md
fibaro.wakeUpDeadDevice(id)
fibaro.callGroupAction("actionName", args)       -- -> ids acted on

-- logging (tag shows in Console and is filterable; see Gotchas for the required tag format)
fibaro.debug(tag, ...) / fibaro.warning(tag, ...) / fibaro.trace(tag, ...) / fibaro.error(tag, ...)

-- variables
fibaro.getGlobalVariable(name)                   -- -> value, lastModified
fibaro.setGlobalVariable(name, value)            -- must exist already (create in Settings or via API)
fibaro.getSceneVariable(name) / fibaro.setSceneVariable(name, value)   -- scenes only, auto-created

-- scenes, profiles, alarm, notifications
fibaro.scene("execute" | "kill", {sceneIds})
fibaro.profile(profileId, "activateProfile")
fibaro.alarm(partitionId, "arm" | "disarm")      -- omit partitionId for the whole house
fibaro.alert("email" | "sms" | "push", {userIds}, "message")
fibaro.emitCustomEvent("EventName")

-- timing
fibaro.setTimeout(ms, fn) -> ref                 -- non-blocking
fibaro.clearTimeout(ref)
fibaro.sleep(ms)                                 -- BLOCKS. Scenes only. See gotchas.
```

Globals are strings on the wire - `tonumber()` anything you plan to compare numerically.

## References

Read the file that matches the task; they are independent.

- `references/scenes.md` - trigger/condition schema, cron and `matchInterval`, `sourceTrigger`
  shapes per trigger type, scene instances, sleep vs setTimeout, controlling scenes from code.
- `references/quickapps.md` - QuickApp lifecycle and `self:` methods, UI elements and callbacks,
  child devices, `net.HTTPClient` / TCP / UDP / WebSocket, MQTT, multi-file QuickApps.
- `references/devices.md` - device object schema, type-by-type actions and properties
  (switches, dimmers, roller shutters, sensors, thermostats, locks), interfaces, device filters.
  Includes a roller-shutter section, since blind/awning control has the most role-dependent quirks.
- `references/rest-api.md` - `api.get/post/put/delete`, endpoint catalog, authentication for
  external clients, and `/api/refreshStates` long-polling for custom hardware integrations.

## Gotchas worth internalising

- **`fibaro.call` is fire-and-forget.** It returns nothing and does not wait for the device.
  To confirm an action landed, poll the property afterwards or subscribe to state changes.
- **`fibaro.sleep` blocks the whole scene instance** and counts against scene runtime limits.
  In QuickApps it is unavailable/discouraged - use `setTimeout` and continuation-passing style.
  All `net` calls are asynchronous; there is no synchronous HTTP anywhere.
- **Scene instances stack.** By default a scene can run multiple concurrent instances; timers
  from a previous instance keep running. Guard with a scene variable or the `Do not allow
  restart` setting when the logic is not idempotent.
- **`sourceTrigger` only exists in a scene's action block**, and its shape differs per trigger
  type - always branch on `sourceTrigger.type` before touching `.value`.
- **Global variables must be created before `setGlobalVariable` works.** Scene variables are
  created on first write; QuickApp variables too, via `self:setVariable`.
- **`api.*` inside Lua bypasses authentication** and returns `data, httpStatus`. Check the
  status; a failed call returns `nil` data rather than raising.
- **Numeric IDs are never stable across gateways.** Never hardcode them in shared code -
  read them from QuickApp variables, global variables, or a name lookup.
- **Z-Wave is slow and lossy.** For anything that moves (blinds, gates, locks), assume the
  device may not respond, add a timeout, and re-read `state`/`value` rather than assuming.
- **The `tag` argument to `fibaro.debug`/`warning`/`trace`/`error` must be `"SCENE###"` or
  `"QUICKAPP###"`** (`###` = the numeric scene or QuickApp id, e.g. `"SCENE157"`,
  `"QUICKAPP23"`) for the HC3 web interface to display and filter the log line correctly. A
  free-text tag (`"MyScene"`, the scene's name, a feature name) still logs but the web UI does
  not attribute or filter it properly. Use the id shown in the scene/QuickApp's URL or its
  `Settings -> Info` panel.

## Working mode

Before starting implementation work with this skill:

1. Ask whether the user wants to **code along** or wants the code written for them.
2. Ask whether **testing the solution is required** - and if so, how (real gateway, an
   emulator such as hc3emu/fibemu, or dry review only). HC3 has no offline test harness
   built in, so decide up front rather than assuming.
