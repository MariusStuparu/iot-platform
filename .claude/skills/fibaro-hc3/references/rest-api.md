# HC3 gateway REST API

Two ways in:

- **From Lua on the gateway** - `api.get/post/put/delete`. Runs with system rights, no
  credentials, relative paths without the `/api` prefix. Returns `data, httpStatus`.
- **From outside** - `http://<gateway>/api/...` with HTTP Basic auth. Same paths.

Every gateway serves interactive Swagger documentation for its own firmware
(Settings -> API documentation in the web UI). That is the definitive endpoint list;
treat the catalog below as the common subset.

## Contents

- [Calling from Lua](#calling-from-lua)
- [Calling from outside](#calling-from-outside)
- [Endpoint catalog](#endpoint-catalog)
- [Executing device actions](#executing-device-actions)
- [Event streaming with refreshStates](#event-streaming-with-refreshstates)
- [Integrating custom hardware](#integrating-custom-hardware)

## Calling from Lua

```lua
local device, status = api.get("/devices/1234")
if status ~= 200 then self:error("read failed", status) return end

api.put("/devices/1234", { properties = { userDescription = "left blind" } })
api.post("/globalVariables", { name = "BlindMode", value = "auto" })
api.delete("/globalVariables/BlindMode")
```

`api.*` returns decoded Lua tables - do not `json.decode` the result. A failure gives
`nil` plus the status code rather than an error.

## Calling from outside

```bash
curl -u user:password http://192.168.1.10/api/devices/1234
curl -u user:password -X POST -H "Content-Type: application/json" \
     -d '{"args":[40]}' \
     http://192.168.1.10/api/devices/1234/action/setValue
```

Notes:

- Create a **dedicated user** on the gateway for integrations rather than reusing the
  admin account; give it only the rooms/devices it needs.
- Credentials are HTTP Basic (base64, not encryption). Keep the traffic on the LAN, or
  use HTTPS if the gateway is exposed.
- The `X-Fibaro-Version: 2` header is expected by some endpoints on newer firmware for
  the v2 response shape.
- Rate-limit yourself. The gateway is a small ARM box; hammering `/devices` in a tight
  loop degrades Z-Wave responsiveness.

## Endpoint catalog

**Devices**

| Endpoint | Purpose |
|---|---|
| `GET /devices` | all devices; supports `?type=`, `?interface=`, `?roomID=`, `?parentId=`, `?enabled=` |
| `GET /devices/{id}` | one device including `properties` and `actions` |
| `PUT /devices/{id}` | rename, move room, change properties |
| `DELETE /devices/{id}` | remove |
| `GET /devices/hierarchy` | full device-type tree for this firmware |
| `POST /devices/filter` | structured filter queries |
| `POST /devices/{id}/action/{actionName}` | run an action, body `{"args":[...]}` |
| `POST /devices/groupAction/{actionName}` | run an action on a filtered set |

**Scenes**

`GET /scenes`, `GET /scenes/{id}`, `POST /scenes`, `PUT /scenes/{id}`,
`DELETE /scenes/{id}`, `POST /scenes/{id}/execute`, `POST /scenes/{id}/executeSync`,
`POST /scenes/{id}/kill`, `POST /scenes/{id}/convert`.

**QuickApps**

`GET /quickApp/{id}/files`, `GET /quickApp/{id}/files/{name}`,
`POST /quickApp/{id}/files`, `PUT /quickApp/{id}/files/{name}`,
`PUT /quickApp/{id}/files` (bulk), `DELETE /quickApp/{id}/files/{name}`,
`GET /quickApp/export/{id}`, `POST /quickApp/import`,
`POST /plugins/restart` with `{"deviceId": id}`,
`POST /plugins/createChildDevice`, `DELETE /plugins/removeChildDevice/{id}`,
`POST /plugins/updateProperty`, `POST /plugins/updateView`.

**Variables, rooms, structure**

`GET|POST /globalVariables`, `GET|PUT|DELETE /globalVariables/{name}`,
`GET|POST /rooms`, `GET|PUT /rooms/{id}`, `GET|POST /sections`,
`GET /settings/info` (serial, firmware, timezone), `GET /settings/location`,
`GET /weather`, `GET /profiles`, `POST /profiles/activeProfile/{id}`.

**Alarm**

`GET /alarms/v1/partitions`, `GET /alarms/v1/partitions/{id}`,
`POST /alarms/v1/partitions/{id}/actions/arm`, `.../actions/disarm`,
`GET /alarms/v1/devices`.

**Events, history, users**

`GET /refreshStates?last={id}`, `GET /events/history?...`, `GET /panels/event`,
`GET /users`, `GET /notificationCenter`, `POST /mobile/push`.

**Z-Wave**

`GET /devices/{id}/parameters`... and `PUT` to write configuration parameters;
`POST /zwave/...` for inclusion/exclusion. Handle with care - a wrong parameter write
can require a factory reset of the module.

## Executing device actions

Equivalent forms:

```lua
fibaro.call(1234, "setValue", 40)
api.post("/devices/1234/action/setValue", { args = { 40 } })
```

```bash
curl -u u:p -X POST -H "Content-Type: application/json" \
     -d '{"args":[40]}' http://hc3/api/devices/1234/action/setValue
```

Actions with no arguments still take `{"args":[]}`.

## Event streaming with refreshStates

This is how you get **push-like** behaviour without polling every device. The gateway
keeps an incrementing event log; you long-poll it with the last id you saw.

```bash
curl -u u:p "http://hc3/api/refreshStates?last=0"
```

Response contains `last` (the new cursor) and a `changes` array of device property
changes, plus events for scenes, variables, alarms. Loop: take `last` from the
response, pass it as `?last=` on the next request. The call blocks briefly until
something happens, so the loop is cheap.

```
GET /api/refreshStates?last=0            -> { last: 4711, changes: [...] }
GET /api/refreshStates?last=4711         -> blocks, then { last: 4712, changes: [...] }
```

A `changes` entry looks like `{ id = 1234, value = 40, ... }` - the fields present
depend on what changed. Filter for the device ids you care about.

Use this for: a Raspberry Pi bridge, a Home Assistant integration, an external
dashboard, or a microcontroller that must react to HC3 state without the HC3 having to
reach out to it.

## Integrating custom hardware

Three viable topologies, in rough order of robustness:

1. **QuickApp as driver.** A QuickApp with the correct device type (e.g.
   `com.fibaro.rollerShutter`) polls or subscribes to your board and mirrors state into
   device properties. Your board only needs to speak one simple protocol. Everything
   downstream - scenes, mobile app, voice assistants - works natively. Preferred.
2. **MQTT.** Board and QuickApp both talk to a broker. Decouples the two, survives
   restarts on either side, easy to debug with `mosquitto_sub`. Good when you already
   run a broker.
3. **Board calls the REST API directly.** Simplest to prototype, worst to maintain:
   credentials live in firmware, device ids are hardcoded, and the board has no way to
   present itself as a device in the Fibaro UI. Acceptable for a one-way "report a
   sensor value into a global variable" link, not for controlling actuators.

Whichever you pick, keep the gateway as the source of truth for *intent* and the board
as the source of truth for *actual position*, and reconcile in the QuickApp.
