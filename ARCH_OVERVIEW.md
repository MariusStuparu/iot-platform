# IoT Sensor Platform — Network & Protocol Architecture

Knowledge-base reference for planning new hardware integrations. Scope: **network communication protocols and how the Fibaro HC3 hub interoperates with edge devices** — not the data pipeline, storage,
or k8s deployment mechanics (see the project's `CLAUDE.md` for those).

## 1. The constraint that shapes everything

The Fibaro HC3 is the integration hub, but its Lua QuickApp runtime (`fibaro`/`api`/`net` globals, sandboxed) has two hard limits that dictate every pattern below:

1. **HC3's MQTT client library can only publish, never subscribe.** A QuickApp can push data out over MQTT but cannot receive anything back that way.
2. **HC3 QuickApps cannot subscribe to system-wide device property-change events.** There is no push-based "device changed" callback available to QuickApp code — everything HC3 needs to know, it must
   ask for by polling `api.get(...)` (HC3's own local REST API) or an external HTTP endpoint on a timer.

Consequently, every integration is either **HC3 emitting via MQTT** (one-way out) or **HC3 polling HTTP on a timer** (pull, one-way per call but round-trippable via a POST). There is no long-lived
push channel into HC3 anywhere in this system.

A third, smaller constraint: the Lua sandbox exposes no HMAC/SHA-256 primitive, so any integration requiring cloud API request-signing (Tuya) has to carry its own pure-Lua SHA-256/HMAC implementation
inside the QuickApp file.

## 2. Network topology

```
                              LAN (192.168.0.0/24)
  ┌───────────────┐   MQTT:1884 (auth)    ┌───────────────────┐
  │  Fibaro HC3   │──────publish───-─────▶│  Mosquitto        │
  │  (Lua sandbox)│                       │  (rpi5-server,    │
  │  .0.x         │◀───HTTP poll/POST─┐   │   NodePort 30802/ │
  └──────┬────────┘                   │   │   30803)          │
         │  HTTP poll (api.get)       │   └───────┬───────────┘
         │  → HC3's own local REST    │           │ MQTT:1883 (anon, in-cluster)
         ▼                            │           ▼
  (HC3 local API, same box)           │   ┌───────────────────┐
                                      │   │ Ingester / Weather│
         ┌────────────────────────────┘   │ Bridge (subscribe)│
         │         │            │         └───────────────────┘
         ▼         ▼            ▼
   Weather Bridge  Midea Bridge  Tado Local     ◀── HTTP sidecars, all rpi5-server,
   :8090/30806     :8001/30804   :4407/30805        polled by HC3 every 30s

   Midea Bridge ──LAN TCP (msmart, per-device port, default 6444)──▶ Midea A/C units
   Tado Local   ──HomeKit (paired once)──▶ Tado thermostats
   Zigbee2MQTT  ──Zigbee radio──▶ WS90 weather station, Tuya smoke sensor (battery only)
                      │
                      └──MQTT publish──▶ Mosquitto :1883 ──▶ WS90: Weather Bridge (cache) + Ingester (direct)
                                                          └─▶ smoke sensor: Ingester (direct, battery only — no HC3 path)

   Fibaro Tuya QuickApp ──HTTPS (cloud, HMAC-SHA256 signed)──▶ Tuya Cloud API (openapi.tuya{eu,us,cn,in}.com)
                                                                     │
                                                              Tuya Zigbee gateway
                                                                     │
                                                            Tuya Zigbee sub-devices
```

Two independent k3s clusters exist behind this (`rpi5-server` and the QNAP `beehive`), but that split is a storage/compute concern — every device-facing protocol described here runs entirely within
the `rpi5-server` LAN segment. See `CLAUDE.md` if the new hardware needs cluster placement decisions.

## 3. Protocol inventory

| Link                                    | Protocol                       | Transport / Port                                        | Direction                           | Auth                                                                                    |
|-----------------------------------------|--------------------------------|---------------------------------------------------------|-------------------------------------|-----------------------------------------------------------------------------------------|
| HC3 → Mosquitto                         | MQTT 3.1.1, publish-only       | TCP 1884 (external listener), NodePort 30803            | HC3 → broker                        | username/password                                                                       |
| Ingester/API/Weather Bridge → Mosquitto | MQTT, subscribe                | TCP 1883 (internal listener, anonymous), NodePort 30802 | broker → subscriber                 | none (in-cluster trust)                                                                 |
| Zigbee2MQTT → Mosquitto                 | MQTT, publish                  | TCP 1883                                                | Z2M → broker                        | none                                                                                    |
| HC3 → HC3 local REST                    | HTTP, `api.get(...)`           | loopback / same device                                  | HC3 → itself                        | HC3 session (implicit)                                                                  |
| HC3 → Weather Bridge                    | HTTP GET, polled               | TCP 8090, NodePort 30806                                | HC3 → bridge                        | none                                                                                    |
| HC3 → Midea Bridge                      | HTTP GET/POST, polled          | TCP 8001, NodePort 30804, `hostNetwork: true`           | HC3 ↔ bridge                        | none                                                                                    |
| Midea Bridge → A/C units                | Midea LAN protocol (msmart-ng) | TCP, per-device port (default 6444)                     | bridge ↔ unit                       | per-device local token + AES key                                                        |
| HC3 → Tado Local                        | HTTP GET/POST, polled          | TCP 4407, NodePort 30805                                | HC3 ↔ bridge                        | none                                                                                    |
| Tado Local → Tado thermostats           | HomeKit (HAP)                  | LAN, one-time pairing                                   | bridge ↔ device                     | HomeKit pairing PIN (one-time)                                                          |
| HC3 (Tuya QuickApp) → Tuya Cloud        | HTTPS REST, polled             | 443, `openapi.tuya{region}.com`                         | HC3 → cloud → gateway → sub-devices | OAuth-style access token (client-credentials grant) + per-request HMAC-SHA256 signature |
| Zigbee2MQTT ↔ Zigbee devices            | Zigbee (802.15.4), channel 11  | radio                                                   | bidirectional                       | Zigbee network key                                                                      |
| HC3 ↔ Z-Wave/native devices             | Z-Wave, HC3-internal           | radio                                                   | bidirectional                       | Z-Wave S0/S2 (HC3-managed, opaque to this doc)                                          |

`k8s/PORT-MAPPINGS.md` is the authoritative live NodePort table if any of the above drift.

## 4. Integration patterns

Every current device family maps onto one of three patterns. When adding new hardware, pick the pattern that fits before writing any code — it determines where the vendor SDK/protocol lives and what
HC3 needs to know.

### Pattern A — Direct MQTT ingestion (no bridge)

Used by: Zigbee2MQTT-native devices consumed straight into the DB (the smoke sensor's battery-level ingestion, see §5.3). Zigbee2MQTT publishes to Mosquitto; the ingester subscribes to `zigbee2mqtt/#` directly and
writes rows. HC3 is not involved in this path at all.

### Pattern B — HC3-published MQTT via the FibaroMQTTBridge QuickApp

Used by: all natively-supported HC3 device types (Z-Wave sensors, Fibaro sockets, Hue lights, Sonos, Tado/Danfoss thermostats once mirrored as HC3 children, smart plugs). The `FibaroMQTTBridge`
QuickApp polls HC3's own local REST API (`api.get("/devices")`) every `pollInterval` seconds (default 30s), diffs each tracked property against its last-seen value, and MQTT-publishes only the changed
ones. **This is push-shaped on the outbound MQTT side, but it is actually implemented as a poll-and-diff loop internally** — because HC3 gives QuickApps no property-change event to hook. New device
types just need adding to `SUPPORTED_TYPES`/`TRACKED_PROPERTIES` in that one file; no bridge service needed if the device already surfaces as a native or child HC3 device.

### Pattern C — HTTP sidecar bridge, polled by a dedicated HC3 QuickApp

Used by: Weather Bridge (WS90 cache), Midea Bridge (A/C LAN control), Tado Local (HomeKit thermostats). This is the pattern for anything HC3 needs **live state from** but that doesn't
speak HC3's native protocols (Zigbee2MQTT payloads, a vendor LAN SDK, HomeKit). A small always-on service does the real protocol work (subscribes to MQTT, or holds a persistent LAN/HomeKit session)
and exposes a **flat, unauthenticated HTTP JSON API on the LAN**. A dedicated HC3 QuickApp polls that HTTP API every ~30s and materializes the result as HC3 child devices (so it shows up in HC3's UI,
automations, and — via Pattern B — gets forwarded to MQTT/the DB automatically). Commands flow the same way in reverse: HC3 QuickApp action handler → `POST` to the bridge → bridge speaks the vendor
protocol → bridge returns new state synchronously → QuickApp applies it immediately, then re-polls a few seconds later to confirm. This is almost certainly the pattern for **new hardware** unless it
either (a) is a native Z-Wave/Zigbee device HC3 already understands, or (b) is cloud-API-only (→ Pattern D).

### Pattern D — Direct cloud API call from the Lua sandbox

Used by: Tuya Zigbee gateway integration. No local bridge process — the QuickApp itself calls the vendor's cloud REST API over HTTPS, on a poll loop, using access-token auth it manages itself
(fetch/cache/refresh). Because the vendor requires per-request HMAC-SHA256 signing and HC3's Lua sandbox has no crypto library, the QuickApp embeds a **from-scratch pure-Lua SHA-256 + HMAC-SHA256
implementation** (see `fibaro/FibaroTuyaIntegration.lua` lines 27–186) purely to compute the `sign` header. Only viable when the vendor's cloud API is reachable from the HC3's network egress and a
stable device/gateway ID is available; adds internet-dependency and cloud rate limits that Patterns A–C don't have.

## 5. Per-integration protocol detail

### 5.1 FibaroMQTTBridge (Pattern B — the backbone)

- Connects to Mosquitto at `mqttBroker:mqttPort` (QuickApp variables, default port 1884) with `clientId = "fibaro-hc3-<mainDeviceId>"`, `keepAlivePeriod = 60`. (HC3's key is `keepAlivePeriod`; until 2026-10-25 the code passed `keepAlive`, which HC3 silently ignores, so the broker saw keepalive 0.)
- **Last Will**: `fibaro/status/connection` = `{"status":"offline"}`, QoS 1, retained — lets subscribers detect an ungraceful HC3/QuickApp disconnect.
- On connect, publishes `{"status":"online"}` to the same topic (QoS 1, retained), then starts a 60s heartbeat on `fibaro/status/heartbeat` (QoS 1, includes `deviceCount`).
- **PUBACK watchdog**: a heartbeat still unacknowledged when the next one is due abandons the client and reconnects. HC3 raises no `closed` event when the broker side vanishes, so without this the QuickApp keeps logging `connected=true` while publishing into a dead socket (2026-10-20 → 10-25, five days of no indoor data). The watchdog arms only after the connection's first PUBACK, so firmware that never emits `published` falls back to plain keepalive.
- Reconnect backoff: starts at 1s, doubles, caps at 60s. One reconnect per failure (`error` + `closed` do not double it), events from abandoned clients are ignored, and reconnects replace the heartbeat loop instead of stacking one per connect.
- **Sensor topic**: `fibaro/devices/{deviceId}/properties/{propertyName}`, QoS 0, not retained. Payload carries full device identity (`deviceId`, `deviceName`, `deviceType`, `roomId`, `roomName`,
  `property`, `value`, `unit`, ISO-8601 `timestamp`) — **downstream consumers derive identity entirely from the JSON body, not from parsing the topic path.** The ingester subscribes to the wildcard
  `fibaro/#` and never inspects topic segments for `{deviceId}`/`{property}`.
- **System-state topics** (poll interval, same loop): `fibaro/system/profile` (QoS 1, retained, on change only), `fibaro/system/variables/{name}` (QoS 0, skips the first/baseline read so restarts
  don't replay stale values), `fibaro/system/scenes/{sceneId}` (QoS 0, on running-state change).
- Device/type/room metadata is cached in-memory for 5 minutes (`cacheExpiry`) via `api.get("/devices")` + `api.get("/rooms/{id}")`, refreshed on a timer, with per-lookup fallback to a single-device
  fetch on cache miss.
- `EXCLUDED_DEVICE_PREFIXES` (`WS90`, `LLM`) stops this QuickApp from double-publishing devices that already have a dedicated Pattern A/C path — **when adding new hardware whose data
  also arrives via a bridge or direct MQTT path, add its HC3 child device name prefix here** or it will be ingested twice.

### 5.2 Weather Bridge (Pattern C — read-only cache)

- `weather-bridge` (Python service, `aiomqtt`) subscribes to the Zigbee2MQTT WS90 topic and caches the latest decoded payload in memory (no persistence — a restart loses the cached reading until the
  next Z2M publish).
- Serves `GET /api/weather/latest` — plain JSON, unauthenticated, on the LAN.
- `FibaroWeatherBridge` polls that endpoint every `pollInterval` seconds (default 30s), `timeout = 10000`ms. HTTP 503 = "no data cached yet" (treated
  as a soft wait, not an error); 200 with `status: "ok"` triggers a child-device property update; anything else is logged and skipped.
- No command path exists here — this integration is strictly HC3-reads-state, since the WS90 doesn't accept commands.

### 5.3 Smoke sensor — Pattern A only, battery level only

The Tuya Zigbee smoke sensor is intentionally **not** bridged to HC3 at all: the ingester subscribes directly to its Z2M topic (`zigbee2mqtt/{smoke_friendly_name}`) via Pattern A and stores only the
`battery` field to `sensor_readings`. There is no Weather Bridge cache, no HC3 QuickApp, no HC3 child device, and no HC3-side automation (push notifications, alarm partitions) for this sensor — the
`smoke`/`battery_low` fields it publishes over Z2M are read off the wire but not persisted or acted on. Battery-level trend is the only thing this platform tracks for it.

### 5.4 Midea Bridge (Pattern C — bidirectional, LAN vendor protocol)

- `midea-bridge` (Python, `msmart-ng`) holds direct LAN connections to each configured A/C unit (`MIDEA_DEVICES`: id, ip, port, token, key) using the Midea local protocol (TCP, default port 6444,
  AES-encrypted with a per-device local token/key pair obtained during vendor app pairing — not renegotiated by this bridge). Runs with `hostNetwork: true` because the Midea LAN protocol needs direct
  L2/L3 access to the units, which a ClusterIP/overlay network would block.
- Per-device `asyncio.Lock` serializes concurrent state queries/commands to the same unit.
- `FibaroMideaIntegration` QuickApp polls `GET /devices/{id}/state` every `pollInterval`s (default 30s) and maps the JSON (`indoor_temp`, `target_temp`, `mode`, `power`, `fan_speed`, `swing_mode`,
  `humidity`) onto HC3 thermostat-shaped properties on a `com.fibaro.temperatureSensor` child (HC3 rejects `com.fibaro.thermostat` as a child-device type, so this is a deliberate type substitution —
  the MQTT bridge picks up thermostat properties by *name*, not by device type).
- Commands: HC3 action handlers (`turnOn`, `setThermostatSetpoint`, `setThermostatMode`, `setSwingMode`, …) `POST` a partial state dict to `/devices/{id}/command`; the bridge applies it via `msmart`
  and returns the resulting full state synchronously, which the QuickApp applies immediately — then re-polls after 2s to reconcile against ground truth. `setCoolAndSetpoint` exists specifically to
  send `power`+`mode`+`target_temp` as **one** command/one LAN round trip rather than two, since two overlapping calls against the bridge's per-device lock produced ambiguous state transitions.
- Reachability is signaled by the vendor SDK's `device.online` flag, not by exceptions — a network failure to the unit no-ops and echoes back stale local state rather than raising, so the bridge
  checks `online` explicitly after every exchange (see `CLAUDE.md` for the full failure-mode rationale).

### 5.5 Tado Local (Pattern C — HomeKit-mediated)

- `tado-local` is a local HomeKit controller: one-time HomeKit pairing (PIN-based) against the physical Tado thermostats gives it a persistent HAP session; no cloud dependency after pairing.
- Exposes unauthenticated REST: `GET /thermostats` (discovery + full state for every zone in one call — HC3 uses this both for initial child-device creation and for the steady-state poll loop) and
  `POST /thermostats/{device_id}/set?temperature={value}` for setpoint changes.
- `FibaroTadoThermostatIntegration` QuickApp: on first run, calls `/thermostats` to discover zones and create one temperature + one humidity + one setpoint child device per zone (`tadoDeviceId`/
  `tadoRole` stored as QuickApp child variables so it survives HC3 restarts without re-discovering). Steady state polls the same endpoint every `pollInterval`s and fans the per-zone state out to the
  corresponding children. Setpoint changes from the HC3 UI POST synchronously, then re-poll 3s later to confirm.

### 5.6 Tuya Zigbee Gateway (Pattern D — cloud, no local bridge)

- `FibaroTuyaIntegration` QuickApp talks directly to `https://openapi.tuya{eu|us|cn|in}.com` (region set via QuickApp variable) — no sidecar service.
- Auth: `GET /v1.0/token?grant_type=1` client-credentials exchange, cached with a 60s-early expiry margin; every subsequent request carries `client_id`, `sign` (HMAC-SHA256, see below), `t` (ms
  timestamp), `sign_method: HMAC-SHA256`, and `access_token` headers.
- Signature: `HMAC-SHA256(secret, client_id + [token] + timestamp + method + "\n" + SHA256(body) + "\n\n" + path)` — standard Tuya Cloud signing, computed by a pure-Lua SHA-256/HMAC the QuickApp
  carries internally (HC3's Lua sandbox has no crypto library).
- Discovery: `GET /v1.0/devices/{gatewayId}/sub-devices` once at startup, mapped by Tuya `category` code (`wsdcg`/`mcs`→temp/humidity, `ldcg`→door/window, `pir`/`rqbj`→motion, `ywbj`→smoke) onto HC3
  child device classes.
- Steady state: polls `GET /v1.0/devices/{id}/status` per sub-device every `pollInterval`s (default 30s) — one HTTP round trip per sub-device per cycle, so this is the pattern most exposed to cloud
  rate limits and internet-outage fragility of everything listed here.

## 6. MQTT topic reference

| Topic                                                 | Publisher                    | QoS | Retained | Consumers                                             |
|-------------------------------------------------------|------------------------------|-----|----------|-------------------------------------------------------|
| `fibaro/devices/{deviceId}/properties/{propertyName}` | FibaroMQTTBridge             | 0   | No       | Ingester (wildcard `fibaro/#`)                        |
| `fibaro/system/profile`                               | FibaroMQTTBridge             | 1   | Yes      | Ingester                                              |
| `fibaro/system/variables/{name}`                      | FibaroMQTTBridge             | 0   | No       | Ingester                                              |
| `fibaro/system/scenes/{sceneId}`                      | FibaroMQTTBridge             | 0   | No       | (logged; no current DB consumer)                      |
| `fibaro/status/heartbeat`                             | FibaroMQTTBridge             | 1   | No       | liveness signal                                       |
| `fibaro/status/connection`                            | FibaroMQTTBridge (incl. LWT) | 1   | Yes      | liveness signal                                       |
| `zigbee2mqtt/ws90_weather_station`                    | Zigbee2MQTT                  | —   | —        | Weather Bridge (cache)                                |
| `zigbee2mqtt/{smoke_friendly_name}`                   | Zigbee2MQTT                  | —   | —        | Ingester (direct, Pattern A, battery field only)      |

Ingester subscribes at `fibaro/#` and `zigbee2mqtt/#` — new topics under either prefix are received automatically; routing to a DB write still requires code (`ingester/src/mqtt_client.py`,
`models.py`).

## 7. Adding new hardware — protocol decision guide

1. **Does it already speak Zigbee or Z-Wave and pair natively to HC3 or Zigbee2MQTT?** → Pattern A/B. No new service; extend `SUPPORTED_TYPES`/`TRACKED_PROPERTIES` in `FibaroMQTTBridge.lua`, or add a
   Z2M topic mapping if it's Zigbee2MQTT-side.
2. **Does it have a LAN protocol/SDK (Python-reachable) but no HC3-native support, and HC3 needs to both read and command it?** → Pattern C. Build a small always-on HTTP sidecar (FastAPI is the
   existing convention) that holds the vendor session, plus a new HC3 QuickApp that polls it and creates child devices. Needs `hostNetwork: true` only if the vendor protocol requires L2/broadcast
   discovery (Midea does; check before assuming).
3. **Is it cloud-API-only, with no local/LAN control surface?** → Pattern D if the request signing is simple enough to hand-roll in Lua (HMAC-SHA256 is the current ceiling — anything needing RSA/JWT
   would be materially harder in-sandbox), otherwise Pattern C with the sidecar doing the cloud calls instead of the vendor's LAN protocol (same shape as Midea, different backend).
4. **Read-only sensor feed with no commands?** → Weather Bridge's pattern (5.2) is the template: MQTT-subscribe-and-cache sidecar, dumb polling QuickApp, no `POST` path needed.
5. Whatever pattern is chosen, remember: (a) HC3 cannot receive push notifications from anything — polling interval is a real latency/load tradeoff, not a formality; (b) if the new device's data could
   also reach the DB via a non-HC3 path (direct MQTT/Z2M), add its HC3 child device name prefix to `EXCLUDED_DEVICE_PREFIXES` in `FibaroMQTTBridge.lua` to avoid double-ingestion — see §5.1.
