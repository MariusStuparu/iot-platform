# IoT Sensor Data Platform — Architecture

> **Last Updated**: 2026-04-08

---

## 1. System Overview

A containerized IoT sensor platform running as a **Kubernetes (k3s) cluster** across two physical hosts that:

1. Collects sensor/device data from a **Fibaro Home Center 3 (HC3)** via MQTT (primary) and REST API (fallback)
2. Bridges a **Zigbee2MQTT** network (Raspberry Pi 5) to the HC3 and ingestion pipeline
3. Bridges **Tado thermostats** via local HomeKit protocol (no cloud dependency)
4. Controls **Midea air conditioning units** over LAN
5. Stores time-series sensor data in **TimescaleDB** (hot: 30 days)
6. Archives older data to **Garage** (S3-compatible object storage) as Parquet files (cold: indefinite)
7. Runs **LLM-powered analysis** (daily digest, anomaly correlation, thermal analysis) on-cluster using llama-cpp-python (Qwen3-4B Instruct 2507)
8. Runs **ML anomaly detection** (Isolation Forest, every 30 min) using pre-trained models loaded from Garage
9. Exposes a **FastAPI** query/processing API with a rule-based fact engine
10. Maintains a **TimescaleDB DR replica** on the QNAP node, synced nightly via pg_dump/restore

### Physical Hosts

| Host          | Hardware                              | Role                                                                                                                 |
|---------------|---------------------------------------|----------------------------------------------------------------------------------------------------------------------|
| `rpi5-server` | Raspberry Pi 5 (8GB, Ubuntu headless) | k3s server node; runs all IoT platform pods; USB Zigbee coordinator for Zigbee2MQTT                                  |
| `beehive`     | QNAP TS-453B                          | **Separate** single-node k3s cluster (`--context default`); hosts Garage cold storage and the TimescaleDB DR replica |

---

## 2. Architecture Diagram

*See `iot-sensor-platform-architecture-topology.png` for the graphical network diagram.*

```mermaid
graph TD
    subgraph hc3["Fibaro HC3 (smart home hub)"]
        MQTTBridge["FibaroMQTTBridge"]
        WeatherBridgeQA["FibaroWeatherBridge"]
        MideaQA["FibaraMideaIntegration"]
        TadoQA["FibaroTadoIntegration"]
    end

    subgraph rpi5["Raspberry Pi 5 (rpi5-server) — k3s server node"]
        Z2M["Zigbee2MQTT\n(systemd)"]
        Mosquitto["Mosquitto\n:1883 / :1884"]
        Ingester["Ingester"]
        TimescaleDB[("TimescaleDB\n:5432")]
        API["FastAPI API\n:8000"]
        Archiver["Archiver"]
        WeatherBridge["Weather Bridge\n:8090"]
        MideaBridge["Midea Bridge\n:8001"]
        TadoLocal["Tado Local\n:4407"]
        MLAnalyst["ML Analyst\n(Isolation Forest)"]
    end

    subgraph beehive["QNAP TS-453B (beehive) — separate single-node k3s cluster"]
        Garage[("Garage\n:3900 S3 / :3903 admin")]
        LLMAnalyst["LLM Analyst\n(Qwen3-4B Instruct)"]
        TimescaleDBDR[("TimescaleDB DR\n:5432")]
        DBDRSync["db-dr-sync\n(CronJob 02:00 UTC)"]
    end

    MideaAC["Midea AC Units (LAN)"]
    TadoBridge["Tado Internet Bridge (LAN)"]
    MQTTBridge -->|" MQTT :1884 "| Mosquitto
    Z2M -->|" MQTT :1883 "| Mosquitto
    Mosquitto -->|" fibaro/# "| Ingester
    Mosquitto -->|" zigbee2mqtt/# (WS90 + smoke battery) "| Ingester
    Mosquitto -->|" zigbee2mqtt/ws90_weather_station "| WeatherBridge
    Ingester -->|asyncpg| TimescaleDB
    API -->|SQLAlchemy| TimescaleDB
    Archiver -->|asyncpg| TimescaleDB
    Archiver -->|S3| Garage
    LLMAnalyst -->|asyncpg| TimescaleDB
    MLAnalyst -->|asyncpg| TimescaleDB
    MLAnalyst -->|" S3 — model load "| Garage
    WeatherBridgeQA -->|" HTTP poll "| WeatherBridge
    MideaQA -->|HTTP| MideaBridge
    TadoQA -->|HTTP| TadoLocal
    MideaBridge -->|" TCP :6444 "| MideaAC
    TadoLocal -->|HomeKit| TadoBridge
    TimescaleDB -->|pg_dump| DBDRSync
    DBDRSync -->|pg_restore| TimescaleDBDR
```

---

## 3. Data Flow

### Sensor Ingestion

1. HC3 Lua QuickApp (`FibaroMQTTBridge`) publishes sensor readings and system state to Mosquitto on port 1884 (password-authenticated external listener)
2. Ingester subscribes to `fibaro/#` — routes `fibaro/system/profile` and `fibaro/system/variables/*` to profile/variable upserts; all other topics to sensor reading inserts
3. If no MQTT messages are received for >90s, REST fallback polls HC3 `/api/devices` and ingests missing data
4. Zigbee2MQTT (Pi 5) publishes `zigbee2mqtt/ws90_weather_station` and `zigbee2mqtt/{smoke_topic}` to Mosquitto port 1883 (internal, anonymous)
5. Ingester subscribes directly to both Z2M topics for database ingestion — WS90 (all fields) and the smoke sensor (battery level only; no HC3 involvement at all for the smoke sensor)

### Weather Bridge

1. Weather Bridge subscribes to the WS90 Z2M topic and caches the latest payload in memory
2. The `FibaroWeatherBridge` HC3 QuickApp polls the bridge via HTTP and updates virtual sensor child devices on HC3

### Cold Storage Archival

1. Archiver runs daily at `ARCHIVE_SCHEDULE_HOUR` UTC (code default 01:00; deployed at 07:00)
2. Queries `sensor_readings` and `facts` older than 25 days
3. Exports as Parquet (zstd compressed) and uploads to the Garage bucket `iot-cold-storage`
4. TimescaleDB retention policy drops raw data at 30 days (5-day safety overlap)
5. Archiver is idempotent — checks cold storage for existing objects before uploading

### LLM Analysis

1. LLM Analyst runs on a schedule (daily digest at 04:00 UTC, anomaly checks every 30 min)
2. Queries TimescaleDB for recent sensor data, facts, and aggregates
3. Runs Qwen3-4B Instruct 2507 Q4_K_M via llama-cpp-python (model loaded from PVC, runs entirely on the `rpi5-server` node's CPU)
4. Stores analysis results as `facts` with `fact_type = 'llm_analysis'`

### ML Anomaly Detection

1. ML Analyst runs every `INFERENCE_INTERVAL_MINUTES` (default 30 min)
2. Loads pre-trained Isolation Forest models from Garage (`ml-models/anomaly/latest/model.joblib`); in-memory cache refreshes every 6 hours
3. Reads from TimescaleDB views: `temp_hour_avg` (interior sensors) and `exterior_sensors` (WS90 weather station)
4. Triggers when `predict() == -1` AND `decision_function() < -anomaly_threshold`
5. Stores results as `facts` with `fact_type = 'ml_anomaly_temp'`
6. Models are trained offline by the `ml/` training pipeline (not a k8s service) and uploaded to Garage

### Disaster Recovery

1. `db-dr-sync` CronJob runs daily at 02:00 UTC
2. Dumps the primary TimescaleDB via `pg_dump -Fc` (connecting via NodePort 30801)
3. Terminates active connections on the DR replica, drops and recreates the database
4. Restores with `pg_restore` using TimescaleDB's `timescaledb_pre_restore()` / `timescaledb_post_restore()` hooks
5. DR replica (`timescaledb-dr`) is a cold standby on the QNAP node — not used for reads; ~1 day stale by design

---

## 4. Kubernetes Services

Twelve services in namespace `iot`:

| Service        | Image                                            | Ports                        | Node        | Depends On               |
|----------------|--------------------------------------------------|------------------------------|-------------|--------------------------|
| mosquitto      | mariusstuparu/iot-platform_mosquitto:latest      | 1883 (anon), 1884 (password) | rpi5-server | —                        |
| timescaledb    | mariusstuparu/iot-platform_db:latest             | 5432                         | rpi5-server | —                        |
| garage         | dxflrs/garage:v2.3.0                             | 3900 (S3 API), 3903 (admin)  | beehive     | —                        |
| ingester       | mariusstuparu/iot-platform_ingester:latest       | —                            | rpi5-server | mosquitto, timescaledb   |
| api            | mariusstuparu/iot-platform_api:latest            | 8000                         | rpi5-server | timescaledb              |
| archiver       | mariusstuparu/iot-platform_archiver:latest       | 9100 (metrics)               | rpi5-server | timescaledb, garage      |
| weather-bridge | mariusstuparu/iot-platform_weather-bridge:latest | 8090                         | rpi5-server | mosquitto                |
| midea-bridge   | mariusstuparu/iot-platform_midea-bridge:latest   | 8001 (hostNetwork)           | rpi5-server | —                        |
| tado-local     | mariusstuparu/iot-platform_tado-local:latest     | 4407 (hostNetwork)           | rpi5-server | —                        |
| llm-analyst    | mariusstuparu/iot-platform_llm-analyst:latest    | 9100 (metrics)               | beehive     | timescaledb              |
| ml-analyst     | mariusstuparu/iot-platform_ml-analyst:latest     | 9100 (metrics)               | rpi5-server | timescaledb, garage      |
| timescaledb-dr | mariusstuparu/iot-platform_db:latest             | 5432                         | beehive     | — (synced by db-dr-sync) |

**CronJobs:**

| CronJob    | Schedule        | Purpose                                                  |
|------------|-----------------|----------------------------------------------------------|
| db-dr-sync | 02:00 UTC daily | Full pg_dump from primary → pg_restore to timescaledb-dr |

### NodePort Assignments

| Service                              | NodePort | Host        |
|--------------------------------------|----------|-------------|
| API                                  | 30800    | rpi5-server |
| TimescaleDB                          | 30801    | rpi5-server |
| Mosquitto (internal)                 | 30802    | rpi5-server |
| Mosquitto (external/HC3)             | 30803    | rpi5-server |
| Midea Bridge                         | 30804    | rpi5-server |
| Tado Local                           | 30805    | rpi5-server |
| Weather Bridge                       | 30806    | rpi5-server |
| Grafana (monitoring)                 | 30807    | rpi5-server |
| Prometheus (monitoring)              | 30808    | rpi5-server |
| Garage S3 API                        | 61900    | beehive     |
| Garage admin (`/health`, `/metrics`) | 61903    | beehive     |

---

## 5. Component Specifications

### 5.1 MQTT Broker — Eclipse Mosquitto

- **Image**: custom (mosquitto:latest base + `entrypoint.sh`)
- **Ports**: `1883` (anonymous, internal cluster traffic), `1884` (password auth, HC3 and external clients)
- **Auth**: `entrypoint.sh` generates `/mosquitto/config/passwd` from env vars `MOSQUITTO_USER`/`MOSQUITTO_PASSWORD` at startup
- **Topics consumed by cluster**:
  - `fibaro/{deviceId}/{property}` — sensor readings
  - `fibaro/system/profile` — active HC3 profile
  - `fibaro/system/variables/{name}` — global variables
  - `zigbee2mqtt/ws90_weather_station` — WS90 weather station data
  - `zigbee2mqtt/{smoke_friendly_name}` — smoke sensor battery level (ingester only; no HC3-facing bridge for this device)

### 5.2 Fibaro HC3 — Lua QuickApps

Five QuickApps deployed on the HC3:

| QuickApp                          | Purpose                                                                             |
|-----------------------------------|-------------------------------------------------------------------------------------|
| `FibaroMQTTBridge`                | Publishes sensor data and system state to Mosquitto via MQTT                        |
| `FibaroWeatherBridge`             | Polls Weather Bridge HTTP, creates 7 virtual sensor children on HC3                 |
| `FibaroTadoThermostatIntegration` | Reads Tado thermostat data via Tado Local, creates child devices on HC3             |
| `FibaroMideaIntegration`          | Controls Midea AC units via Midea Bridge HTTP API                                   |
| `FibaroTuyaIntegration`           | Integrates Tuya Zigbee gateway sub-devices via Tuya Cloud API (HMAC-SHA256 signing) |

**MQTT payload format** (FibaroMQTTBridge):

```json
{
  "deviceId": 42,
  "deviceName": "Living Room Temp",
  "deviceType": "com.fibaro.temperatureSensor",
  "property": "value",
  "value": 22.5,
  "unit": "°C",
  "timestamp": "2026-01-15T14:30:00Z",
  "roomId": 5,
  "roomName": "Living Room"
}
```

### 5.3 Data Ingester

- **Stack**: Python 3.14, `aiomqtt`, `asyncpg`, `httpx`, `APScheduler`
- **MQTT subscriptions**: `fibaro/#` and `zigbee2mqtt/#` (filtered internally to `ws90_weather_station` and `{SMOKE_Z2M_DEVICE}`)
- **Routing**: `fibaro/system/profile` → profile upsert; `fibaro/system/variables/{name}` → variable upsert; `zigbee2mqtt/{smoke}` → battery-only sensor reading insert; all others → sensor reading insert
- **REST fallback**: Polls HC3 `/api/devices` every 60s when MQTT is stale (>90s without messages) using Basic auth
- **Resilience**: `ensure_tables()` creates system-state tables idempotently at startup via `CREATE TABLE IF NOT EXISTS`
- **Error logging**: Writes failures to `ingestion_errors` table

### 5.4 TimescaleDB

- **Image**: custom (timescale/timescaledb:latest-pg17 + `init.sql` baked in)
- **Port**: `5432`
- **Schema source of truth**: `db/init.sql`
- **Schema evolution**: Alembic (managed by API container at startup: `alembic upgrade head`)

### 5.5 FastAPI Processing API

- **Stack**: Python 3.14, FastAPI, SQLAlchemy 2.0 async, Alembic, pydantic-settings, structlog
- **Port**: `8000`
- **Startup**: Runs `alembic upgrade head` before binding
- **Fact engine**: Background task running every `FACT_ENGINE_INTERVAL` seconds (default 30), reads rules from `rules.yml` (hot-reload via file mtime), applies rules to recent readings, stores derived
  facts with per-device cooldown

### 5.6 Archiver

- **Stack**: Python 3.14, `asyncpg`, `minio` (generic S3 client, points at Garage), `pyarrow`, `structlog`
- **Schedule**: Runs once on startup, then daily at `ARCHIVE_SCHEDULE_HOUR` UTC (code default 01:00; deployed at 07:00)
- **Exports**: `sensor_readings` and `facts` tables, data older than `ARCHIVE_AFTER_DAYS` (default 25)
- **Format**: Parquet (zstd), one file per table per day
- **Idempotent**: Checks cold storage for existing objects before uploading; safe to re-run

### 5.7 Garage Cold Storage

- **Image**: `dxflrs/garage:v2.3.0`, run with `--single-node`
- **Ports**: `3900` (S3 API, NodePort 61900), `3903` (admin: `/health` + token-gated `/metrics`, NodePort 61903)
- **Cluster**: beehive (QNAP) — a *separate* k3s cluster, so archiver/ml-analyst reach it over the LAN by node IP + NodePort, not by ClusterIP
- **Region**: `s3_region = "garage"` — clients must sign SigV4 with this region (`STORAGE_REGION`)
- **Bucket**: `iot-cold-storage` (configurable via `STORAGE_BUCKET`)
- **Layout**:
  ```
  iot-cold-storage/
  ├── sensor_readings/YYYY/MM/DD/data.parquet
  ├── facts/YYYY/MM/DD/data.parquet
  └── ml-models/anomaly/latest/model.joblib
  ```

### 5.8 Weather Bridge

- **Stack**: Python 3.14, `aiomqtt`, FastAPI, pydantic-settings, structlog
- **Port**: `8090`
- **Why it exists**: HC3's MQTT library can only publish, not subscribe. The bridge subscribes to the WS90's Zigbee2MQTT topic, caches the latest payload in memory, and serves it via HTTP for `FibaroWeatherBridge` QuickApp polling.
- **Endpoints**: `GET /api/weather/latest`, `GET /health`

### 5.9 Midea Bridge

- **Stack**: Python 3.14, `msmart-ng`, FastAPI, pydantic-settings, structlog
- **Port**: `8001` (hostNetwork: true — requires direct L2/L3 access to AC units)
- **Features**: Per-device async locks to prevent race conditions during concurrent state queries and commands
- **Endpoints**: `GET /health`, `GET /devices`, `GET /devices/{id}/state`, `POST /devices/{id}/command`

### 5.10 Tado Local Bridge

- **Image**: custom wrapper around [AmpScm/TadoLocal](https://github.com/AmpScm/TadoLocal)
- **Port**: `4407` (hostNetwork: true — requires LAN access to Tado Internet Bridge)
- **Why it exists**: Replaces Tado Cloud API with direct HomeKit protocol to the Tado Internet Bridge. Eliminates cloud dependency and latency.
- **Pairing**: One-time pairing via HomeKit PIN; credentials persisted in PVC (`/data/tado-local.db`)
- **Endpoints**: `GET /zones`

### 5.11 LLM Analyst

- **Stack**: Python 3.14, `llama-cpp-python`, `asyncpg`, structlog
- **Model**: Qwen3-4B Instruct 2507 Q4_K_M (stored on PVC `llm-models-pvc`, ~2.3 GiB). Non-thinking variant — the thinking build would emit `<think>` blocks and break the anchored `^NO_INSIGHT\b`
  match.
- **Schedule**: Daily digest + thermal analysis at 04:00 UTC; anomaly correlation check every 30 minutes
- **Knowledge base**: `knowledge/devices.json` and `knowledge/rooms.json` — provides context about the home layout and device roles
- **Analysis types**:
  - `llm_daily_digest` — narrative summary of home environment for the past 24h (temperatures, motion, lights, battery status)
  - `llm_thermal_analysis` — identifies thermal leakage patterns (indoor drop vs exterior cold)
  - `llm_anomaly_correlation` — correlates recent facts from the rule engine to find patterns
- **Output**: Stored as `facts` rows in TimescaleDB with `fact_type = 'llm_*'`
- **Node**: beehive (QNAP) — model inference runs on QNAP CPU

### 5.12 ML Analyst

- **Stack**: Python 3.14, `scikit-learn` (joblib), `asyncpg`, structlog
- **Schedule**: Runs every `INFERENCE_INTERVAL_MINUTES` (default 30 min)
- **Model source**: Pre-trained Isolation Forest loaded from Garage at `ml-models/anomaly/latest/model.joblib`; in-memory cache refreshes every 6 hours (every 12 cycles)
- **Data sources**: Reads from TimescaleDB views — `temp_hour_avg` (interior hourly averages, 5–6 features) and `exterior_sensors` (WS90 weather station, 3 features)
- **Anomaly trigger**: `predict() == -1` AND `decision_function() < -ANOMALY_THRESHOLD`
- **Output**: Stored as `facts` rows in TimescaleDB with `fact_type = 'ml_anomaly_temp'`
- **Training pipeline**: Models are trained offline by the `ml/` directory (fetch → train → upload to Garage); this is not a k8s service
- **Port**: 9100 (Prometheus metrics only, ClusterIP — no NodePort)
- **Node**: rpi5-server

### 5.13 TimescaleDB DR Replica

- **Image**: `mariusstuparu/iot-platform_db:latest` (same as primary)
- **Type**: StatefulSet, 1 replica
- **Port**: 5432 (ClusterIP only — no external NodePort)
- **Node**: beehive (`qnap-k3s-q186b09436`)
- **Storage**: 20Gi PVC
- **Sync**: `db-dr-sync` CronJob (daily at 02:00 UTC):
  1. `pg_dump -Fc` from primary via NodePort 30801
  2. Terminate active connections, drop + recreate DR database
  3. `pg_restore` with `timescaledb_pre_restore()` / `timescaledb_post_restore()` hooks
- **Purpose**: Cold standby; not used for reads. ~1 day stale by design (full dump/restore, not streaming replication)

### 5.14 Raspberry Pi 5 — Zigbee2MQTT

The Pi 5 is a **headless Ubuntu server** (no display). Its roles:

1. **k3s server node** — orchestrates the entire Kubernetes cluster
2. **Zigbee2MQTT host** — runs as a systemd service with USB Zigbee coordinator

Zigbee devices bridged:

- **Ecowitt WS90** — ultrasonic weather station (temperature, humidity, wind speed/direction, UV index, solar radiation, barometric pressure, rainfall)
- **Tuya Zigbee smoke sensor** — publishes to `zigbee2mqtt/{SMOKE_Z2M_DEVICE}`; Ingester stores its battery level only, direct to the database. No HC3-facing bridge exists for this device.

---

## 6. Database Schema

Defined in `db/init.sql` (source of truth). Schema evolution via Alembic (owned by API).

### Tables

| Table              | Type                 | Description                                                          |
|--------------------|----------------------|----------------------------------------------------------------------|
| `devices`          | Regular              | Device registry, upserted on first reading                           |
| `sensor_readings`  | Hypertable           | Time-series readings, compressed after 7 days, dropped after 30 days |
| `facts`            | Hypertable           | Derived facts from rule engine, LLM, and ML — retained 90 days       |
| `sensor_hourly`    | Continuous aggregate | Hourly averages (materialized, indefinite)                           |
| `profiles`         | Regular              | HC3 active profile tracking (no retention policy)                    |
| `global_variables` | Regular              | HC3 global variable values (no retention policy)                     |
| `ingestion_errors` | Regular              | Ingestion error log for debugging                                    |

### Key Design Notes

- `sensor_readings` has no real PK — SQLAlchemy uses composite `primary_key=True` on `(time, device_id, property)` as a mapper workaround
- `facts` uses composite PK `(time, id)` as required by TimescaleDB hypertables
- `property` is a Python reserved word — always use `Column("property", Text, ...)` in SQLAlchemy
- `facts.metadata` column — ORM attribute is `metadata_` (to avoid collision with SQLAlchemy's `metadata`), Pydantic schema uses `validation_alias="metadata_"`
- `SensorHourly` uses a separate `DeclarativeBase` (`_ViewBase`) to stay out of Alembic's metadata

---

## 7. Data Lifecycle

| Stage      | Storage            | Retention                    | Format                               |
|------------|--------------------|------------------------------|--------------------------------------|
| Live       | TimescaleDB        | 0–7 days                     | Uncompressed rows                    |
| Warm       | TimescaleDB        | 7–30 days                    | Compressed chunks                    |
| Cold       | Garage             | 25+ days (indefinite)        | Parquet (zstd)                       |
| Aggregated | TimescaleDB        | Indefinite                   | `sensor_hourly` continuous aggregate |
| DR replica | TimescaleDB (QNAP) | Rolling (full replace daily) | PostgreSQL native                    |

The 5-day overlap between cold archive start (day 25) and hot data drop (day 30) is a safety buffer ensuring no data loss during the archival window.

---

## 8. MQTT Topics

| Topic Pattern                       | QoS | Retained | Handler                                |
|-------------------------------------|-----|----------|----------------------------------------|
| `fibaro/{deviceId}/{property}`      | 0   | No       | Ingester: sensor reading               |
| `fibaro/system/profile`             | 1   | Yes      | Ingester: profile upsert               |
| `fibaro/system/variables/{name}`    | 0   | No       | Ingester: variable upsert              |
| `zigbee2mqtt/ws90_weather_station`  | 0   | No       | Weather Bridge cache                   |
| `zigbee2mqtt/{smoke_friendly_name}` | 0   | No       | Ingester: battery-only sensor reading   |

---

## 9. API Endpoints

| Method | Path                 | Description                                                    |
|--------|----------------------|----------------------------------------------------------------|
| GET    | `/health`            | DB + MQTT TCP check (200 or 503)                               |
| GET    | `/devices`           | List all devices                                               |
| GET    | `/devices/{id}`      | Device detail + latest readings (DISTINCT ON property)         |
| GET    | `/readings`          | Query readings (filters: device_id, property, from, to, limit) |
| GET    | `/readings/latest`   | Latest reading per device (DISTINCT ON device_id)              |
| GET    | `/facts`             | Query facts (filters: device_id, fact_type, from, to, limit)   |
| GET    | `/aggregates/hourly` | Query `sensor_hourly` continuous aggregate                     |

OpenAPI docs: `kubectl -n iot port-forward svc/api 8000:8000` → `http://localhost:8000/docs`

---

## 10. Environment Variables

Configured as Kubernetes Secrets in `k8s/secrets.yaml` (template in `secrets.yaml.example`).

| Variable                        | Used By                        | Description                                                                                       |
|---------------------------------|--------------------------------|---------------------------------------------------------------------------------------------------|
| `POSTGRES_USER/PASSWORD/DB`     | ingester, archiver, ml-analyst | TimescaleDB credentials                                                                           |
| `DATABASE_URL`                  | api                            | Full asyncpg DSN (`postgresql+asyncpg://...`)                                                     |
| `HC3_HOST/USER/PASSWORD`        | ingester                       | Fibaro HC3 for REST fallback                                                                      |
| `MQTT_BROKER/PORT`              | ingester, weather-bridge       | MQTT broker hostname and port                                                                     |
| `MOSQUITTO_USER/PASSWORD`       | mosquitto                      | External listener auth (auto-generates passwd file)                                               |
| `FACT_ENGINE_INTERVAL`          | api                            | Seconds between fact engine cycles (default 30)                                                   |
| `RULES_FILE`                    | api                            | Path to rules YAML inside container                                                               |
| `STORAGE_ENDPOINT`              | archiver, ml-analyst           | Cold-storage endpoint; cross-cluster, so node IP + NodePort (`192.168.0.150:61900`)               |
| `STORAGE_ACCESS_KEY/SECRET_KEY` | archiver, ml-analyst           | Garage S3 key pair (`garage key create`)                                                          |
| `STORAGE_SECURE`                | archiver, ml-analyst           | TLS for the cold-storage connection (default false)                                               |
| `STORAGE_REGION`                | archiver, ml-analyst           | SigV4 signing region; must match Garage's `s3_region` (default `garage`) — not optional           |
| `STORAGE_BUCKET`                | archiver, ml-analyst           | Cold storage bucket (default `iot-cold-storage`)                                                  |
| `ARCHIVE_AFTER_DAYS`            | archiver                       | Archive data older than N days (default 25)                                                       |
| `ARCHIVE_SCHEDULE_HOUR`         | archiver                       | UTC hour for daily archive run (code default 1, deployed at 7)                                    |
| `HTTP_PORT`                     | weather-bridge                 | Listen port (default 8090)                                                                        |
| `SMOKE_Z2M_DEVICE`              | ingester                       | Zigbee2MQTT smoke friendly name — battery-only ingestion                                          |
| `MIDEA_DEVICES`                 | midea-bridge                   | JSON array of AC device configs                                                                   |
| `TADO_LOCAL_BRIDGE`             | tado-local                     | Tado Internet Bridge LAN IP                                                                       |
| `TADO_LOCAL_PIN`                | tado-local                     | HomeKit pairing PIN                                                                               |
| `MODEL_PATH`                    | llm-analyst                    | Path to GGUF model file on PVC                                                                    |
| `INFERENCE_INTERVAL_MINUTES`    | ml-analyst                     | Minutes between anomaly detection cycles (default 30)                                             |
| `MODELS_PREFIX`                 | ml-analyst                     | Cold-storage path to the Isolation Forest model (default `ml-models/anomaly/latest/model.joblib`) |
| `ANOMALY_THRESHOLD`             | ml-analyst                     | Decision function threshold for anomaly trigger (default 0.1)                                     |

---

## 11. Common Operations

```bash
# Build, push, and deploy a single service
just build-deploy api

# Deploy all services in dependency order
just deploy-all

# View logs
just logs ingester
just logs api
just logs llm-analyst
just logs ml-analyst
just logs tado-local

# Show pod/svc/pvc status
just status

# Connect to database
kubectl -n iot exec -it statefulset/timescaledb -- psql -U iot_admin -d iot_sensors

# Trigger manual archive run
kubectl -n iot rollout restart deployment/archiver

# Download LLM model (one-time Job)
kubectl apply -f k8s/llm-analyst.yaml   # includes model download Job

# Inspect cold storage (Garage has no web console; note the --context)
kubectl --context default -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage

# Trigger manual DR sync
kubectl -n iot create job --from=cronjob/db-dr-sync db-dr-sync-manual-$(date +%s)

# Train and upload ML model (offline, from ml/ directory)
cd ml && uv run python -m ml.run_training
```

---

## 12. Monitoring

Lightweight **kube-prometheus-stack** (Prometheus + Grafana) runs on the Pi 5:

| Service    | NodePort |
|------------|----------|
| Grafana    | 30807    |
| Prometheus | 30808    |

Configured with aggressive resource limits for ARM64. AlertManager disabled to minimize footprint. Retention: 7 days / 2 GB.

---

## 13. Future Extensibility

- **WebSocket streaming** — FastAPI WebSocket endpoint for real-time sensor data (replaces polling for any future dashboard)
- **Web dashboard** — Browser-based sensor/control UI served from the QNAP API (no dedicated hardware needed)
- **Alerting service** — Watches the facts table and sends notifications (push, email, Telegram)
- **Multi-node cluster expansion** — Join QNAP to the Pi cluster as a real worker node (today it is a wholly separate k3s cluster hosting Garage and the TimescaleDB DR replica)
- **Additional Zigbee devices** — Pi 5 Zigbee2MQTT can bridge any Zigbee-compatible sensor
- **AI HAT+ 2 upgrade** — When Hailo-10H NPU is available on Pi 5, migrate llama-cpp inference to NPU for lower CPU load and faster tokens
- **ML model versioning** — Formalize the `ml/` training pipeline with experiment tracking and automated cold-storage uploads on model improvement
- **TimescaleDB streaming replication** — Replace the daily pg_dump DR sync with WAL-based streaming for a lower RPO
