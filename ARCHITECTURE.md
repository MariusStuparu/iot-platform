# IoT Sensor Platform — Architecture

How the platform is laid out, how data moves through it, and how the Fibaro HC3 hub talks to
everything else. For day-to-day commands see `README.md`; `k8s/PORT-MAPPINGS.md` is the
authoritative NodePort table.

## 1. Overview

The platform:

1. Collects sensor and device data from a **Fibaro Home Center 3 (HC3)** over MQTT — the only live
   path. A once-a-day HC3 REST poll backfills battery levels.
2. Ingests **Zigbee2MQTT** devices directly: an Ecowitt WS90 weather station, Sonoff smart plugs
   (power / energy / current / voltage) and, optionally, a smoke sensor's battery level.
3. Bridges **tado°** thermostats over local HomeKit and **Midea** air conditioners over their LAN
   protocol, so the HC3 can read and command them.
4. Stores time series in **TimescaleDB** (hot, 30 days) and archives older data to **Garage**
   (S3-compatible) as Parquet (cold, indefinite).
5. Exposes a **FastAPI** query API with a rule-based fact engine.
6. Derives insights: **ml-analyst** (anomaly models, energy and battery forecasts, room thermal
   performance) and **llm-analyst** (an on-CPU LLM that narrates them).
7. Sends a daily and monthly **email digest** and serves a small **web dashboard**.
8. Keeps a **disaster-recovery TimescaleDB replica** on a second, independent cluster.

### Two clusters, not two nodes

| Cluster          | Hardware            | Runs                                                                                          |
|------------------|---------------------|-----------------------------------------------------------------------------------------------|
| `main-cluster`   | arm64 single-board computer, headless Ubuntu | every platform pod; Zigbee2MQTT as a systemd unit with a USB Zigbee coordinator |
| `backup-cluster` | amd64 NAS           | Garage cold storage, the TimescaleDB DR replica and its sync CronJob                          |

They are **independent single-node k3s installs** with separate API servers, not a server +
worker pair. Both have an `iot` namespace and some service names exist in both, so every command
for the backup side needs `--context backup-cluster`. Because there is no shared cluster network,
`archiver` and `ml-analyst` reach Garage over the LAN via node IP + NodePort, and Prometheus on
`main-cluster` scrapes the backup side the same way.

## 2. The HC3 constraint that shapes the integrations

The HC3's sandboxed Lua runtime has two hard limits:

1. **Its MQTT client can publish but not subscribe.** Nothing can be pushed *into* the HC3 over MQTT.
2. **QuickApps get no system-wide "device changed" event.** Anything the HC3 needs to know, it has
   to poll — either its own REST API (`api.get(...)`) or an external HTTP endpoint.

So every HC3 integration is either **HC3 publishing over MQTT** (one way out) or **HC3 polling HTTP
on a timer** (with a `POST` for commands). There is no long-lived push channel into the HC3.

## 3. Diagram

```mermaid
graph TD
    subgraph hc3["Fibaro HC3"]
        MQTTBridge["FibaroMQTTBridge"]
        WeatherQA["FibaroWeatherBridge"]
        MideaQA["FibaroMideaIntegration"]
        TadoQA["FibaroTadoThermostatIntegration"]
        LlmQA["FibaroLlmInsightsBridge"]
    end

    subgraph main["main-cluster"]
        Z2M["Zigbee2MQTT (systemd)"]
        Mosquitto["Mosquitto :1883 / :1884"]
        Ingester["Ingester"]
        DB[("TimescaleDB :5432")]
        API["FastAPI :8000"]
        Archiver["Archiver"]
        WeatherBridge["Weather Bridge :8090"]
        MideaBridge["Midea Bridge :8001"]
        TadoLocal["tado-local :4407"]
        ML["ml-analyst"]
        LLM["llm-analyst"]
        Mailer["mailer"]
        Dash["dashboard"]
    end

    subgraph backup["backup-cluster"]
        Garage[("Garage :3900 / :3903")]
        DR[("TimescaleDB DR")]
        Sync["db-dr-sync (CronJob)"]
    end

    MQTTBridge -->|"MQTT :1884"| Mosquitto
    Z2M -->|"MQTT :1883"| Mosquitto
    Mosquitto -->|"fibaro/#, zigbee2mqtt/#"| Ingester
    Mosquitto -->|"zigbee2mqtt/ws90…"| WeatherBridge
    Ingester -->|"/zones"| TadoLocal
    Ingester --> DB
    API --> DB
    Archiver --> DB
    Archiver -->|"S3 (LAN)"| Garage
    ML --> DB
    ML -->|"S3 — models"| Garage
    LLM --> DB
    Mailer --> DB
    Dash --> API
    WeatherQA -->|"HTTP poll"| WeatherBridge
    MideaQA -->|"HTTP"| MideaBridge
    TadoQA -->|"HTTP"| TadoLocal
    LlmQA -->|"HTTP poll"| API
    MideaBridge -->|"TCP :6444"| MideaAC["Midea A/C units"]
    TadoLocal -->|"HomeKit"| TadoBridge["tado° Internet Bridge"]
    DB -->|"pg_dump via NodePort"| Sync
    Sync -->|"pg_restore"| DR
```

## 4. Integration patterns

Every device family fits one of three patterns. When adding hardware, pick the pattern first — it
decides where the vendor protocol lives and what the HC3 needs to know.

### Pattern A — Direct MQTT ingestion, no HC3

Zigbee2MQTT publishes to Mosquitto and the ingester consumes `zigbee2mqtt/#` straight into the
database. Used by the WS90 (alongside its Weather Bridge path), the Sonoff smart plugs and the
optional smoke-sensor battery feed.

Smart plugs migrated from HC3 keep their **existing HC3 device ids** (`Z2M_PLUGS`), so their
history continues across the cutover. Their readings are written **on change only**, mirroring
what the HC3 bridge used to do; plug liveness is tracked by a Prometheus gauge rather than by row
recency.

### Pattern B — HC3 publishes via the FibaroMQTTBridge QuickApp

Used by every device the HC3 manages natively (Z-Wave sensors, Fibaro plugs, Hue lights, Sonos,
thermostat children, …). The QuickApp polls `api.get("/devices")` every `pollInterval`
(default 30 s), diffs each tracked property against the last value seen, and publishes only the
changes. It looks push-shaped from the broker's side, but inside it is a poll-and-diff loop.

New device types need only an entry in `SUPPORTED_TYPES` / `TRACKED_PROPERTIES` in that file.

### Pattern C — HTTP sidecar bridge polled by a dedicated QuickApp

Used by the Weather Bridge, Midea Bridge and tado-local. A small always-on service does the real
protocol work (an MQTT subscription, a vendor LAN session, a HomeKit pairing) and exposes a flat,
**unauthenticated** HTTP JSON API on the LAN. A QuickApp polls it and materialises the result as
HC3 child devices, which Pattern B then forwards to MQTT and the database. Commands flow back as a
`POST` to the bridge, which answers synchronously with the new state.

This is the default choice for new hardware that is neither a native Z-Wave/Zigbee device nor
already on Zigbee2MQTT. A sidecar can equally hold a vendor *cloud* session when no LAN protocol
exists.

## 5. Components

### 5.1 HC3 QuickApps and scenes (`fibaro/`)

| Script                              | Kind     | What it does                                                                                     |
|-------------------------------------|----------|--------------------------------------------------------------------------------------------------|
| `FibaroMQTTBridge`                  | QuickApp | Pattern B publisher: device properties plus profile / global-variable / scene state             |
| `FibaroWeatherBridge`               | QuickApp | Polls the Weather Bridge; creates WS90 child sensors                                             |
| `FibaroTadoThermostatIntegration`   | QuickApp | Polls tado-local `/thermostats`; temperature, humidity and setpoint children per zone            |
| `FibaroMideaIntegration`            | QuickApp | Polls and commands the Midea Bridge; thermostat-shaped child per A/C unit                        |
| `FibaroLlmInsightsBridge`           | QuickApp | Polls `GET /insights/llm/summary` (default every 300 s); mirrors insights into children and global variables |
| `FibaroAutoCooling`                 | Scene    | Duty-cycles the Midea A/C (run window + cooldown), with a door-open override                     |
| `FibaroHomePresence`                | Scene    | Geofence enter/leave → per-person presence variables, push notification, home/away/night profile |

**FibaroMQTTBridge details**

- Connects with `clientId = "fibaro-hc3-<id>"` and `keepAlivePeriod = 60` (HC3's key; `keepAlive`
  is silently ignored).
- Last Will on `fibaro/status/connection` = `{"status":"offline"}` (QoS 1, retained). It publishes
  `online` there on connect, then a 60 s heartbeat on `fibaro/status/heartbeat`.
- **PUBACK watchdog.** The HC3 raises no `closed` event when the broker side vanishes, so a
  heartbeat still unacknowledged when the next one is due abandons the client and reconnects.
  Without this, the QuickApp keeps reporting `connected=true` while publishing into a dead socket.
- Reconnect backoff starts at 1 s, doubles, and caps at 60 s.
- Device and room metadata is cached for 5 minutes.
- `EXCLUDED_DEVICE_PREFIXES` (`WS90`, `LLM`) skips HC3 devices whose data already reaches the
  database another way. **Add a prefix here for any new device that also arrives via Pattern A**,
  or it will be ingested twice.

### 5.2 Mosquitto

Two listeners:

- **1883** — anonymous, for in-cluster clients and Zigbee2MQTT (NodePort 30802).
- **1884** — password-authenticated, for the HC3 and other external clients (NodePort 30803).

`entrypoint.sh` generates the password file from `MOSQUITTO_USER` / `MOSQUITTO_PASSWORD` at start.

### 5.3 Ingester

- **Stack:** Python, `aiomqtt`, `asyncpg`, `httpx`, APScheduler.
- **MQTT:** subscribes to `fibaro/#` and `zigbee2mqtt/#`. Device identity comes from the JSON
  body, never from the topic path.
- **Routing:**
  - `fibaro/system/profile` and `fibaro/system/variables/*` → upserts;
  - other `fibaro/*` → sensor readings;
  - `zigbee2mqtt/*` → WS90, plugs or smoke battery, by friendly name.
- **Battery poller:** HC3 REST, once a day at 16:10 UTC, `batteryLevel` and `dead` only.
- **Tado poller:** `GET /zones` on tado-local every 60 s. Writes `heating`, `target_temp`, `mode`
  and `window_open` (change-only) onto the zone's existing HC3 setpoint-child id.
- Failures are logged to `ingestion_errors`. System-state tables are also created idempotently at
  startup.

### 5.4 Weather Bridge

Exists because the HC3 cannot subscribe to MQTT. It subscribes to the WS90 topic, caches the latest
payload in memory, and serves `GET /api/weather/latest` (port 8090, NodePort 30806). It returns 503
until the first payload arrives. Read-only: there is no command path.

### 5.5 Midea Bridge

- **Stack:** Python, `msmart-ng`, FastAPI.
- **Network:** `hostNetwork: true` on port 8001 (NodePort 30804), because the Midea LAN protocol
  needs direct L2/L3 access to the units.
- **Units:** each is configured in `MIDEA_DEVICES` (id, ip, port, local token + AES key). A
  per-device `asyncio.Lock` serialises queries and commands.
- **Commands:** `POST /devices/{id}/command` applies a partial state and returns the resulting full
  state. `setCoolAndSetpoint` sends power + mode + setpoint as one LAN round trip.
- **Reachability** is read from the SDK's `device.online` flag, not from exceptions: msmart
  swallows network errors and echoes stale state. An unacknowledged command answers HTTP 502.
- **Facts:** writes `ac_started` / `ac_stopped` / `ac_settings_changed` directly, from its own
  state-transition tracker.

### 5.6 tado-local

- Wraps [AmpScm/TadoLocal](https://github.com/AmpScm/TadoLocal).
- Pairs once over HomeKit (PIN) with the **tado° Internet Bridge** and keeps the pairing on a PVC.
- Serves REST on port 4407 (NodePort 30805):
  - `GET /thermostats` and `POST /thermostats/{id}/set` for the HC3 QuickApp;
  - `GET /zones` for the ingester.
- Open-window detection comes from an optional tado° cloud sync.

### 5.7 TimescaleDB and the API

- **TimescaleDB:** a custom image (`timescale/timescaledb` pg17 + `db/init.sql`). `init.sql` owns the
  schema; Alembic (run by the API at startup) owns its evolution.
- **API:** FastAPI on SQLAlchemy 2.0 async, port 8000 (NodePort 30800).
- **Fact engine:** a background loop (every `FACT_ENGINE_INTERVAL`, default 30 s) evaluates
  `api/app/rules.yml`. The file is hot-reloaded on mtime change, and each rule has a per-device
  cooldown.

### 5.8 Archiver

Runs once on startup, then daily at `ARCHIVE_SCHEDULE_HOUR` UTC (code default 01:00, deployed
07:00). It exports `sensor_readings` and `facts` older than `ARCHIVE_AFTER_DAYS` (25) as zstd
Parquet, one file per table per day. It is idempotent: an object already in Garage is skipped.

The S3 client must sign with `region="garage"`; see `STORAGE_REGION` in `README.md`.

### 5.9 ml-analyst

Every `INFERENCE_INTERVAL_MINUTES` (default 30) it runs four independent steps. A failure in one
does not stop the others.

| Step              | Output facts                                                        |
|-------------------|---------------------------------------------------------------------|
| Anomaly detection | `ml_anomaly_temp`, `ml_anomaly_energy`, `ml_anomaly_current`, `ml_anomaly_voltage` |
| Energy forecast   | `ml_forecast_energy`                                                |
| Battery forecast  | `ml_forecast_battery` (daily per battery device)                    |
| Room thermal      | `ml_thermal_room` (daily per room)                                  |

- **Models** are trained offline by `ml/` (not a k8s service), uploaded to Garage, and loaded from
  there with a 6-hour in-memory cache.
- **Plug energy** is computed from `plug_energy_hourly` with carry-forward of the last reported
  wattage, because plug readings are change-only.
- **Room thermal** fits a per-room overnight cooling rate (Newton's law of cooling) and compares
  it with that room's own recent baseline. It also lists events such as openings while heating.

### 5.10 llm-analyst

- **Model:** Qwen3-4B Instruct 2507 (Q4_K_M GGUF on a PVC) via `llama-cpp-python`, on the
  main-cluster CPU.
- **Inputs:** `knowledge/devices.json` and `knowledge/rooms.json` supply home-layout context.

| UTC          | Analysis                 | Fact type             |
|--------------|--------------------------|-----------------------|
| 04:00        | Per-room daily digest    | `llm_room_digest`     |
| 05:00        | Narrates thermal flags   | `llm_room_thermal`    |
| 06:00        | Battery replacement note | `llm_battery_insight` |
| periodic     | Anomaly correlation      | `llm_anomaly_insight` |

- **Thermal narration:** the thermal step only describes rooms that ml-analyst flagged. Rooms
  without a flag get no LLM call.
- **Claude shadow arm:** runs the same prompts on the Claude API, with results logged to
  `llm_ab_runs` only. It is present but disabled (`CLAUDE_ENABLED=0`).

### 5.11 mailer

A pure formatter. Every sentence it sends is an existing `facts.description`.

- **Schedule:** a daily digest and a monthly energy report, timed in local wall-clock (`MAIL_TZ`).
- **Delivery:** SMTP.
- **No duplicate emails:** a report is recorded in `mailer_sent_reports` *before* it is sent, so a
  pod restart never re-sends it, and anything more than `MAIL_MAX_CATCHUP_HOURS` overdue is
  dropped.

### 5.12 dashboard

SolidJS + Vite, served by nginx (NodePort 30880). It reads the API only.

### 5.13 DR replica (`backup-cluster`)

`db-dr-sync` is a CronJob on `backup-cluster`, daily at 07:00 UTC. It:

1. runs `pg_dump -Fc` against the primary through NodePort 30801;
2. drops and recreates the DR database;
3. restores it with TimescaleDB's pre- and post-restore hooks.

The replica is a cold standby, never read from, and up to a day stale by design.

### 5.14 Monitoring

- **Prometheus + Grafana:** kube-prometheus-stack on `main-cluster`. Grafana is on NodePort 30807
  and Prometheus on 30808. Retention is 7 days / 2 GB, and AlertManager is disabled.
- **Alerts:** Grafana unified alerting (`k8s/grafana-alerts.yaml`) and `PrometheusRule`s
  (`k8s/prometheus-rules.yaml`), e.g. cold storage down, archiver stale, HC3 and plug staleness.
- **Backup side:** `backup-cluster` exposes kube-state-metrics (61081), node-exporter (61100) and
  Garage `/metrics` (61903) for cross-cluster scraping.

## 6. Protocol inventory

| Link                              | Protocol                        | Transport / port                  | Auth                                     |
|-----------------------------------|---------------------------------|-----------------------------------|------------------------------------------|
| HC3 → Mosquitto                   | MQTT 3.1.1, publish only        | TCP 1884 / NodePort 30803         | username + password                      |
| Cluster clients, Z2M → Mosquitto  | MQTT                            | TCP 1883 / NodePort 30802         | none (trusted LAN)                       |
| HC3 → its own REST API            | HTTP `api.get`                  | loopback                          | implicit                                 |
| HC3 → Weather / Midea / tado-local | HTTP, polled                   | 8090 / 8001 / 4407                | none                                     |
| HC3 → API (LLM insights)          | HTTP, polled                    | 8000 / NodePort 30800             | none                                     |
| Ingester → HC3 (battery poll)     | HTTP REST                       | HC3 port 80                       | Basic auth                               |
| Midea Bridge → A/C units          | Midea LAN protocol (msmart-ng)  | TCP, default 6444                 | per-device local token + AES key         |
| tado-local → tado° Internet Bridge | HomeKit (HAP)                  | LAN                               | one-time HomeKit pairing                 |
| Zigbee2MQTT ↔ Zigbee devices      | Zigbee 802.15.4                 | radio (channel in `fibaro/ZIGBEE.md`) | Zigbee network key                   |
| HC3 ↔ Z-Wave devices              | Z-Wave                          | radio                             | S0/S2, HC3-managed                       |
| archiver / ml-analyst → Garage    | S3 (SigV4, region `garage`)     | NodePort 61900 on `backup-cluster` | access key + secret                     |

## 7. MQTT topics

| Topic                                                 | Publisher        | QoS | Retained | Consumer                                  |
|-------------------------------------------------------|------------------|-----|----------|-------------------------------------------|
| `fibaro/devices/{deviceId}/properties/{property}`     | FibaroMQTTBridge | 0   | no       | Ingester                                  |
| `fibaro/system/profile`                               | FibaroMQTTBridge | 1   | yes      | Ingester                                  |
| `fibaro/system/variables/{name}`                      | FibaroMQTTBridge | 0   | no       | Ingester                                  |
| `fibaro/system/scenes/{sceneId}`                      | FibaroMQTTBridge | 0   | no       | none (not stored)                         |
| `fibaro/status/heartbeat`                             | FibaroMQTTBridge | 1   | no       | liveness                                  |
| `fibaro/status/connection`                            | FibaroMQTTBridge (incl. LWT) | 1 | yes | liveness                                |
| `zigbee2mqtt/ws90_weather_station`                    | Zigbee2MQTT      | —   | —        | Weather Bridge, Ingester                  |
| `zigbee2mqtt/{plug_friendly_name}`                    | Zigbee2MQTT      | —   | —        | Ingester (change-only)                    |
| `zigbee2mqtt/{smoke_friendly_name}`                   | Zigbee2MQTT      | —   | —        | Ingester (battery only, optional)         |

New topics under either prefix reach the ingester automatically, but storing them needs code in
`ingester/src/mqtt_client.py` and `models.py`.

## 8. Data

### Tables (`db/init.sql` + Alembic)

| Table                 | Kind        | Notes                                                                 |
|-----------------------|-------------|-----------------------------------------------------------------------|
| `devices`             | regular     | Upserted by every write path                                          |
| `sensor_readings`     | hypertable  | Compressed after 7 days, dropped after 30                             |
| `facts`               | hypertable  | Composite PK `(time, id)`, retained 90 days                           |
| `profiles`            | regular     | HC3 active profile                                                    |
| `global_variables`    | regular     | HC3 global variables                                                  |
| `ingestion_errors`    | regular     | Ingestion failures                                                    |
| `llm_ab_runs`         | regular     | Every LLM run (local and, when enabled, Claude), paired by `run_id`   |
| `mailer_sent_reports` | regular     | Mailer de-duplication (created by the mailer)                         |

Continuous aggregates (indefinite):

- `temp_hour_avg`, `humid_hourly`, `motion_hourly`, `hue_lights_hourly`;
- `batteries_drain`, `exterior_sensors`, `wind_direction_hourly`;
- `plug_power_hourly`, `plug_energy_hourly`, `plug_current_hourly`, `plug_voltage_hourly`.

There is no `sensor_hourly` view.

### Lifecycle

| Stage      | Storage                  | Retention                    | Format                  |
|------------|--------------------------|------------------------------|-------------------------|
| Live       | TimescaleDB              | 0–7 days                     | uncompressed rows       |
| Warm       | TimescaleDB              | 7–30 days                    | compressed chunks       |
| Cold       | Garage                   | from day 25, indefinite      | Parquet (zstd)          |
| Aggregated | TimescaleDB              | indefinite                   | continuous aggregates   |
| DR         | TimescaleDB, `backup-cluster` | replaced daily          | PostgreSQL              |

The 5-day overlap between archiving (day 25) and the retention drop (day 30) is a safety buffer.

### Cold storage layout

```
iot-cold-storage/
├── sensor_readings/YYYY/MM/DD/data.parquet
├── facts/YYYY/MM/DD/data.parquet
└── ml-models/…                      # trained models, loaded by ml-analyst
```

## 9. API

| Method | Path                                          | Description                                               |
|--------|-----------------------------------------------|-----------------------------------------------------------|
| GET    | `/health`                                     | DB + MQTT check (503 when degraded)                       |
| GET    | `/devices`, `/devices/{id}`                   | Device registry; detail includes latest readings          |
| GET    | `/readings`, `/readings/latest`               | Raw readings / latest per device                          |
| GET    | `/facts`                                      | Facts (filters: device, type, time range, limit)          |
| GET    | `/aggregates/hourly/from/{from_date}/limit/{limit}` | Every continuous aggregate from a date             |
| GET    | `/insights/llm`, `/insights/llm/types`, `/insights/llm/summary` | LLM insights, used by the HC3 and dashboard |

OpenAPI docs are served at `/docs`.

## 10. Adding new hardware

1. **Pairs natively with the HC3 (Z-Wave/Zigbee)?** Use Pattern B. Extend `SUPPORTED_TYPES` /
   `TRACKED_PROPERTIES` in `FibaroMQTTBridge.lua`; no new service.
2. **On Zigbee2MQTT and only needs storing?** Use Pattern A. Add a mapping in the ingester.
3. **Has a LAN or cloud API the HC3 must read and command?** Use Pattern C:
   - a FastAPI sidecar holding the vendor session;
   - a QuickApp that polls it and creates child devices.

   Use `hostNetwork: true` only if the protocol needs L2/broadcast access (Midea does).
4. **Read-only feed?** Copy the Weather Bridge: a subscribe-and-cache sidecar and a polling QuickApp
   with no `POST` path.
5. **Always:**
   - The HC3 cannot receive pushes, so the polling interval is a real latency/load trade-off.
   - If a device's data can also reach the database without going through the HC3, add its HC3
     name prefix to `EXCLUDED_DEVICE_PREFIXES`.
