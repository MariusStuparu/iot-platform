# fibaro/tests — offline harnesses for the HC3 Lua scenes and QuickApps

HC3 scenes and QuickApps normally can only be tested by pasting them into the hub
and waiting. These harnesses load a scene or QuickApp into a sandboxed Lua
environment with stubbed `fibaro` / `api` / `net` / `mqtt` tables and a
controllable clock, so a 30-minute duty cycle or a five-minute poll interval runs
in microseconds and every branch is reachable without touching the house.

Every `fibaro/*.lua` file in this project has a harness. Scenes (plain chunks
with no entry point — `FibaroAutoCooling.lua`) use the
lighter scene-only stub from `autocool_harness.lua`. QuickApps (long-lived class
instances with `onInit`, child devices, and async HTTP/MQTT — everything else)
need HC3's tiny class runtime stubbed too; `weather_bridge_harness.lua` is the
reference implementation of that stub, and every other QuickApp harness here
copies its stub section rather than reinventing it.

## Running

```bash
just test-lua                                    # all harnesses
lua fibaro/tests/autocool_harness.lua            # one, from the repo root
lua fibaro/tests/autocool_harness.lua /tmp/x.lua # against another copy of the scene
```

Requires a `lua` binary (`brew install lua`). Exit code is non-zero on failure.

The harnesses are Lua 5.5 locally; **HC3 runs Lua 5.3**. That gap is fine for
control flow but not for everything — the float-to-string behaviour that
`setTimestamp()` works around in `FibaroAutoCooling.lua` differs between the two,
so a passing harness is not a substitute for reading what the hub actually logs
after a deploy.

## Two harness shapes

**Scene harnesses** (`autocool_harness.lua`) load the
scene as a plain chunk into a stubbed `env` and run it with `w.run()` — one call
per scene trigger. `sourceTrigger` is mutated directly on `w.env` between runs to
simulate which condition fired.

**QuickApp harnesses** (everything else) additionally stub:
- `class 'Name' (Base)` — HC3's class macro, registering `Name` as a global in
  the sandboxed `env` with proper `__index` inheritance.
- The `QuickApp` singleton (`w.QuickApp`) — methods are attached to it the same
  way `function QuickApp:onInit()` attaches them on the real hub. `w.init()`
  loads the chunk, then calls `QuickApp:onInit()` itself, matching what HC3 does
  on QuickApp startup.
- `QuickAppChild` — the base class for child-device handlers, with
  `debug`/`trace`/`warning`/`error`/`getVariable`/`setVariable`/`updateProperty`.
- `self:createChildDevice(params, classRef)` / `self:initChildDevices(classMap)`
  — `existing_children` in the world options simulates children that survived a
  QuickApp restart; `block_create_child` simulates HC3 failing to create one.
- `net.HTTPClient()` — `:request()` fires `success`/`error` **synchronously** by
  default (harmless simplification: nothing here has a code path that depends on
  a response racing a timer), driven by a per-test `http_responder(url, options)
  -> status, data` function. `data` can be a plain Lua table — `json.decode` is a
  passthrough when handed one, since the scripts under test never inspect raw
  wire bytes. `json.encode`/`json.decode` also do a real string round-trip for
  anything that legitimately needs one (e.g. asserting on an outgoing POST body).
- `fibaro.setTimeout` / `clearTimeout` — the same virtual-clock timer queue as
  the scene harnesses, advanced with `w.advance(seconds)`.

Two QuickApps needed more than that baseline, documented in their own harness
headers: `mqtt_bridge_harness.lua` adds a fake `mqtt.Client.connect(...)` (event
listeners + `:publish()` capture) and a path-aware `api.get` responder;
`llm_insights_bridge_harness.lua` adds an opt-in **async** HTTP mode (queues a
request instead of resolving it immediately, flushed on demand) to exercise its
in-flight-request overlap guard, plus the same faithful Global Variable
semantics as `autocool_harness.lua` (see below).

## autocool_harness.lua

Covers `FibaroAutoCooling.lua`: window start, deadline stop, early stop under the
minimum-run floor, manual-override release, cooldown, overdue-window recovery,
survival of a killed scene instance, and the door-open safety override (stopping
a session regardless of who started it, including the race window right after a
scene-initiated start before the QuickApp's mode child has caught up, and
resuming monitoring without forcing a start when the door closes). 17
scenarios total; scenarios 10-17 are the regression tests for
`docs/superpowers/specs/2026-08-05-door-override-design.md`.

It was written to reproduce a real failure (2026-07-31): the A/C started and then
ran until stopped by hand. Three HC3 behaviours combined to cause it, and the
stubs model each one deliberately:

| HC3 behaviour | Why it matters |
|---|---|
| `fibaro.getGlobalVariable` returns `""` for a missing variable | An existence probe built on it never detects absence, so `ensureStateGvs()` silently created nothing |
| `fibaro.setGlobalVariable` on a missing variable is a silent no-op | `AC_UNTIL` was never persisted, and nothing raised |
| Scene 141 has `restart: true` | A new trigger kills the running instance, taking its pending `fibaro.setTimeout` with it |

The result: the tick loop read `AC_UNTIL` back as `0`, decided the window was not
its own, stood down 60 seconds after every start, and left the unit running.

To confirm the harness still has teeth, run it against the pre-fix scene:

```bash
git show 7b0f83e:fibaro/FibaroAutoCooling.lua > /tmp/before.lua
lua fibaro/tests/autocool_harness.lua /tmp/before.lua   # 16 failures, incl. "3 starts"
```

## weather_bridge_harness.lua

Covers `FibaroWeatherBridge.lua` — the reference QuickApp harness; see "Two
harness shapes" above for what its stub provides. All 18 `SENSOR_DEFS` children created and
reused across a restart, every sensor's `value`/`unit`/`log` on a full poll
(including the two `convert` sensors — kPa→mmHg via the 7.50062 factor — and the
`rain_status` boolean→0/1 / `rain_intensity` `logLabels` formatting), a field
missing from one response leaving its child untouched, HTTP 503 handling, and
`createChildDevice` failing for one sensor without blocking the rest. 6
scenarios, 99 checks.

## midea_integration_harness.lua

Covers `FibaroMideaIntegration.lua`, including the bidirectional command path
(`turnOn`/`setCoolAndSetpoint`/`setThermostatMode`/`setThermostatFanMode`/
`startVentilation`/`setSwingMode` POSTing to the bridge and re-applying the
echoed state). 11 scenarios, 65 checks. Two real behaviours worth knowing before
touching this script:

- **`startVentilation` doesn't reject an unrecognized speed the way its
  siblings do.** `setSwingMode`/`setThermostatFanMode` both send nothing and
  just warn on an unknown name. `startVentilation` warns too, but still sends
  `{power=true, mode=5}` with `fan_speed` simply omitted — the
  `self:_sendCommand(cmd)` call sits outside the `if fanSpeed then` branch.
- **`_applyState`'s `thermostatOperatingState` only special-cases Heat.**
  `power=true, mode=4` (Heat) is the one case that reports `"heating"`; every
  other powered-on mode — including Dry (`mode=3`) — reports `"cooling"`, even
  though Dry isn't cooling. Not flagged as a bug, just a real quirk the harness
  pins down explicitly rather than assuming away.

## mqtt_bridge_harness.lua

Covers `FibaroMQTTBridge.lua`'s device-cache filtering (type + excluded-name-
prefix + room resolution), the connected-gating on `onDevicePropertyUpdated`,
unit inference (including the amp/volt disambiguation by device *name*), the
poll-loop baseline mechanism that turns polling into change events, heartbeat +
retained-online publishing, reconnect backoff (doubling, capped at 60s), and
`mqtt:publish` failures logging instead of crashing. 11 scenarios, 95 checks.
Three real behaviours worth knowing:

- **`pollScenes` does not skip its first observation.** Unlike
  `pollGlobalVariables` (which explicitly gates `if prev ~= nil`), the scene
  poller's guard is `if prev == nil or prev ~= running then publish() end` — it
  publishes on the very first poll of every scene, same as `pollActiveProfile`
  (no baseline guard at all). Only global variables suppress their first-
  observation publish.
- **The MQTT `"error"` event never clears `self.connected`** — only `"closed"`
  does. `connectMQTT`'s error listener logs and calls `scheduleReconnect()` but
  leaves `self.connected` at whatever it was, so `onDevicePropertyUpdated` can
  keep attempting to publish through an errored client during that gap.
- **`self:getVariable("mqttBroker") or "192.168.1.100"` never actually falls
  back on real hardware** — a missing HC3 QuickApp variable reads back as `""`
  (truthy in Lua), not `nil`, same "reads fail silently" semantics noted in
  project memory for global variables. The `tonumber(...)`-guarded vars
  (`mqttPort`, `pollInterval`) are unaffected since `tonumber("")` is `nil`.

## tado_thermostat_harness.lua

Covers `FibaroTadoThermostatIntegration.lua`: discovery creating three children
per thermostat (thermostat/humidity/setpoint, disambiguated by a `tadoRole`
variable), the first response entry winning as `_primaryDeviceId` regardless of
numeric device ID, only the primary device's state mirroring onto the parent
tile, reusing children across a restart, mode mapping, and `setThermostatSetpoint`
edge cases (non-numeric value, no primary discovered yet, the happy path, and
the `setHeatingThermostatSetpoint` alias). 8 scenarios, 58 checks.

Needed one addition to the QuickApp stub baseline: a `QuickApp:updateProperty`
on the top-level singleton (the shared stub only had it on `QuickAppChild`,
since `FibaroWeatherBridge.lua` never calls it at the top level — this script does,
to mirror the primary zone onto the parent tile).

## llm_insights_bridge_harness.lua

Covers `FibaroLlmInsightsBridge.lua`: per-room child + Global Variable creation
from a comma-separated `rooms` variable, the anomaly child's 0/1 value logic, the
`_lastGvValue` no-op-write cache, HTTP 503 handling, the in-flight-request
overlap guard (`self._polling`), and the "Operation canceled" fast-retry path
(15s instead of a full `pollInterval`, with log deduplication). 11 scenarios, 62
checks.

Reuses `autocool_harness.lua`'s faithful Global Variable stub (missing variable
reads back `""` from `fibaro.getGlobalVariable`, a write to one that was never
created is a silent no-op, only `api.get("/globalVariables/{name}")` sees a
genuine 404) rather than a weaker one, since this script's `_ensureGvOnce` exists
specifically because of that HC3 behaviour.

Two things worth knowing:

- **`roomPascalKey("Kid's Bedroom")` produces `KidSBedroom`, not
  `KidsBedroom`.** `name:gmatch("[%w]+")` splits on the apostrophe, tokenizing
  into `"Kid"`, `"s"`, `"Bedroom"` — the lone `"s"` gets capitalized as its own
  segment. A room name with punctuation adjacent to a single letter produces a
  Global Variable name that reads oddly.
- **The `self._polling` overlap guard is unreachable via this script's own
  timer chain** — `_schedulePoll` (the only thing that arms the next poll) only
  runs from inside the previous request's success/error callback, so as long as
  a request is unresolved, no second timer ever exists to fire. The harness
  exercises the guard by calling `_pollInsights()` directly a second time while
  the first is still queued — a stray/duplicate external trigger, not something
  this script's own loop can produce on its own.

## home_presence_harness.lua

Covers `FibaroHomePresence.lua`: leave/enter for each person in `PEOPLE`
(Person A, Person B), correct global variable + push message per person/direction,
the configured `NOTIFY_USER_IDS` list on every alert, no-op behavior for an
unknown user id, an unrecognized `sourceTrigger.value`, a non-`location`
trigger type, a nil `sourceTrigger` (manual run) — and the profile-switching
logic added afterward: away profile when the last person leaves, re-evaluating
day/night (not just standing pat) when a leave still leaves someone else
home, home vs. night profile selection including exact boundary times
(`night_time`/`morning_time` themselves) and the midnight wrap-around, and
custom `night_time`/`morning_time` global variables overriding the built-in
defaults. 16 scenarios, 38 checks.

Unlike the other harnesses here, this scene calls `hub.*` rather than
`fibaro.*` (matching the block-scene-to-Lua conversion it was built from), so
the stub world only implements `hub.debug` / `hub.getGlobalVariable` /
`hub.setGlobalVariable` / `hub.alert` / `hub.profile` — there is no `fibaro`
table in its environment at all. It also substitutes `os.date` with a fixed
`opts.now` string, since the scene reads the current time straight from the
Lua stdlib rather than through `hub.*`, and a real clock would make the
day/night tests non-deterministic.

## Adding a harness for another scene or QuickApp

Copy `newWorld()`/the stub section from `autocool_harness.lua` (scenes) or
`weather_bridge_harness.lua` (QuickApps), and stub only what the script under test
actually calls. The stubs must reproduce HC3's *observed* behaviour, not its
documented behaviour — the two differ, and every discrepancy noted above is one
this project paid for.
