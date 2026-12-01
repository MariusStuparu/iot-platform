# HC3 Lua scenes

## Contents

- [Anatomy of a Lua scene](#anatomy-of-a-lua-scene)
- [The conditions block](#the-conditions-block)
- [Condition types](#condition-types)
- [Operators](#operators)
- [Time and date conditions](#time-and-date-conditions)
- [Alarm conditions](#alarm-conditions)
- [sourceTrigger](#sourcetrigger)
- [Scene variables](#scene-variables)
- [Scene instances and timing](#scene-instances-and-timing)
- [Controlling scenes from code](#controlling-scenes-from-code)
- [Scene REST objects](#scene-rest-objects)

## Anatomy of a Lua scene

A Lua scene has two editor sections:

- **CONDITION** - a single Lua table literal describing triggers and conditions.
  It is data, not executable logic. No function calls here.
- **ACTION** - the Lua code that runs when the scene fires. `sourceTrigger` is
  available here as an implicit global.

A scene with only an ACTION block is valid but can only be started manually or by
another scene.

Both `fibaro.*` and `hub.*` work in the ACTION block; `hub.*` is the newer alias used
by Fibaro's current scene documentation. They are the same functions.

```lua
-- CONDITION
{
  conditions = {
    { type = "device", id = 201, property = "value", operator = "==", value = true,
      duration = 30, isTrigger = true },
  },
  operator = "all"
}

-- ACTION
if sourceTrigger.type == "device" then
  hub.call(353, "turnOn")
end
```

## The conditions block

Top level:

| Field | Meaning |
|---|---|
| `conditions` | array of condition tables |
| `operator` | `"all"` (AND) or `"any"` (OR) across the array |

Per condition:

| Field | Meaning |
|---|---|
| `type` | what kind of event - see below |
| `id` | device / partition / zone id, where the type has one |
| `property` | the property being watched, e.g. `value`, `state`, `cron`, `sunset` |
| `operator` | comparison, see below |
| `value` | expected value |
| `duration` | seconds the condition must hold before it counts (default `0`) |
| `isTrigger` | `true` = this can start the scene; `false` = it is only a guard that must also be satisfied |

`isTrigger` is the field people get wrong. A scene needs at least one `isTrigger = true`
condition to run automatically. Conditions with `isTrigger = false` are evaluated at
trigger time only.

Nested condition groups are supported: an entry in `conditions` may itself be
`{ conditions = { ... }, operator = "any" }`, which lets you express `A and (B or C)`.

## Condition types

| `type` | Triggered by |
|---|---|
| `device` | a device property change |
| `global-variable` | a global variable value change |
| `date` | clock, cron expression, sunrise/sunset |
| `weather` | gateway weather data (temperature, humidity, wind, condition) |
| `location` | a user entering/leaving a geofenced location |
| `alarm` | alarm partition armed/disarmed/breached |
| `custom-event` | `fibaro.emitCustomEvent(name)` |
| `profile` | active profile change |
| `climate` | climate zone / heating panel change |
| `se-start` | gateway (scene engine) start - use for init-on-boot scenes |
| `manual` / `user` | manual execution; appears in `sourceTrigger`, not normally written as a condition |
| `panic` | panic mode |

Device condition properties are just device properties: `value`, `value2`, `state`,
`batteryLevel`, `power`, `energy`, `centralSceneEvent`, `sceneActivation`, `dead`, etc.
See `devices.md`.

## Operators

Value comparison: `==`, `!=`, `>`, `>=`, `<`, `<=`, and `anyValue` (fires on any change).

Date comparison: `match`, `match==`, `match!=`, `match>`, `match>=`, `match<`, `match<=`,
and `matchInterval`.

## Time and date conditions

`property = "cron"` with a 6-field value array:

```lua
value = { "minutes", "hours", "day-of-month", "month", "day-of-week", "year" }
```

`"*"` means any. Comma lists are allowed per field. Day-of-week is `1` = Monday.

```lua
{ "0",  "10", "*",  "*", "*",   "*"    }  -- every day at 10:00
{ "*",  "*",  "28", "*", "*",   "*"    }  -- every minute of the 28th
{ "30", "14", "*",  "*", "1,3", "*"    }  -- 14:30 Mondays and Wednesdays
```

A window uses two cron conditions with `operator = "all"`:

```lua
{ type = "date", property = "cron", operator = "match>=", value = {"0","12","*","*","*","*"} },
{ type = "date", property = "cron", operator = "match<",  value = {"0","13","*","*","*","*"} },
```

Repeating interval - `matchInterval` takes a start date plus an interval in seconds:

```lua
{ type = "date", property = "cron", operator = "matchInterval", isTrigger = true,
  value = { date = {"0","12","1","5","*","2023"}, interval = 300 } }   -- every 5 min
```

Sun events use `property = "sunrise"` or `"sunset"` with `value` as an **offset in
minutes** (negative = before):

```lua
{ type = "date", property = "sunset",  operator = "==", value = 0,   isTrigger = true },
{ type = "date", property = "sunrise", operator = "==", value = -30, isTrigger = true },
```

Sunrise/sunset times are also readable from the gateway device (id 1) properties
`sunriseHour` / `sunsetHour` as `"HH:MM"` strings.

## Alarm conditions

`type = "alarm"` with `property` one of:

| Property | Meaning |
|---|---|
| `armed` | the partition with the given `id` is armed |
| `breached` | the partition with the given `id` is breached |
| `homeArmed` | the whole house is armed |
| `homeBreached` | the house is breached |

```lua
{ type = "alarm", property = "homeBreached", operator = "==", value = true, isTrigger = true }
```

## sourceTrigger

Available in the ACTION block only. A table describing what started this instance.
`sourceTrigger.type` is always present; everything else depends on the type.

| `type` | Other fields |
|---|---|
| `device` | `id`, `property`, `value` |
| `global-variable` | `name`, `value` |
| `date` | `property` (`cron`, `sunrise`, `sunset`), `value` |
| `alarm` | `id`, `property`, `value` |
| `custom-event` | `name` |
| `location` | `id` (user), `property`, `value` |
| `profile` | `id` |
| `weather` | `property`, `value` |
| `user` / `manual` | `id` (user id), `property` (e.g. `execute`) |
| `se-start` | - |

**Field name caveat:** the table above matches Fibaro's official docs, but at least one
production HC3 gateway has been observed sending `deviceID` instead of `id` for
`type = "device"` triggers — confirmed against real hub debug logs, not just inferred.
Don't assume either name; inspect it while developing:

```lua
hub.debug("SCENE157", json.encode(sourceTrigger))  -- 157 = this scene's own id, hardcoded
```

(`"Scene"` also logs, but the HC3 web Console only attributes/filters it correctly when the tag
is `"SCENE###"` with the scene's own numeric id. Unlike device ids, a scene has no API to read
its own id at runtime, so this is one case where hardcoding an id in the source is unavoidable —
read it off the scene's URL or `Settings -> Info` panel. See the tag-format gotcha in `SKILL.md`.)

Manual vs automatic - the common branch:

```lua
if sourceTrigger.type == "user" or sourceTrigger.type == "manual" then
  -- someone pressed Run in the app: skip the guards
else
  -- automatic: apply full logic
end
```

Multi-trigger scenes branch on the trigger:

```lua
if sourceTrigger.type == "date" and sourceTrigger.property == "sunrise" then
  if sourceTrigger.value == -30 then hub.call(353, "setValue", 75)
  elseif sourceTrigger.value == 0 then hub.call(353, "turnOff") end
end
```

Scene-controller buttons (Keyfob, The Button, Dimmer 2 double-click) arrive as a device
trigger on `centralSceneEvent`, where `value` is itself a table:

```lua
-- sourceTrigger = { type="device", id=354, property="centralSceneEvent",
--                   value = { keyId = 1, keyAttribute = "Pressed" } }
local key  = sourceTrigger.value.keyId
local attr = sourceTrigger.value.keyAttribute   -- "Pressed", "HeldDown", "Released",
                                                -- "Pressed2", "Pressed3"...
```

Older modules instead expose the `sceneActivation` property, whose `value` is a plain
number encoding button + gesture per the device manual.

## Scene variables

Scoped to one scene, persisted between runs, created on first write.

```lua
hub.setSceneVariable("previousTemp", hub.getValue(15, "value"))
local prev = hub.getSceneVariable("previousTemp")
```

Use these instead of global variables for scene-local state - global variables must be
predefined in Settings and clutter the shared namespace. Values are strings; `tonumber`
before comparing.

## Scene instances and timing

- Multiple instances of the same scene can run concurrently unless the scene's
  *Allow to restart a running scene* setting says otherwise. Timers scheduled by an
  instance die with that instance.
- `fibaro.sleep(ms)` blocks the instance. It is fine for short device sequencing
  (e.g. 200 ms between Z-Wave commands) and wrong for anything measured in minutes.
- `fibaro.setTimeout(ms, fn)` is non-blocking but only survives while the instance is
  alive. For long delays, prefer a second scene triggered by a cron condition, or a
  QuickApp, which is a long-lived process.
- Guarding against overlapping runs:

```lua
if hub.getSceneVariable("running") == "true" then return end
hub.setSceneVariable("running", "true")
-- ... work ...
hub.setSceneVariable("running", "false")
```

## Controlling scenes from code

```lua
fibaro.scene("execute", {12, 13})
fibaro.scene("kill", {12})

-- equivalent REST, useful when you need the response or extra arguments
api.post("/scenes/12/execute", { args = { foo = "bar" } })
api.post("/scenes/12/kill")
api.post("/scenes/12/convert")            -- block -> lua conversion
local scene = api.get("/scenes/12")
local running = api.get("/scenes/12").isRunning
```

Arguments passed via `args` appear to the scene as globals in the ACTION block.

## Scene REST objects

`GET /api/scenes` returns objects with, among others: `id`, `name`, `type`
(`lua` / `scenario` / `magic`), `mode` (`automatic` / `manual`), `content` (the ACTION
Lua source), `conditions`, `isRunning`, `enabled`, `roomId`, `maxRunningInstances`,
`restart`, `hidden`, `protectedByPin`.

Creating or updating a scene programmatically is `POST /api/scenes` /
`PUT /api/scenes/{id}` with `content` and `conditions` as strings/objects. This is how
external tooling deploys scene code - see `rest-api.md`.
