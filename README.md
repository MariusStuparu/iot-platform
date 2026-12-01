# IoT Sensor Platform

A containerized IoT sensor platform deployed across **two separate single-node k3s clusters** — `main-cluster` running the platform, and `backup-cluster` hosting Garage cold storage and a disaster-recovery TimescaleDB clone. It collects sensor data from a Fibaro HC3 smart home hub via MQTT (primary) and polls the HC3 REST API on a schedule to collect battery drain data, bridges an Ecowitt WS90 weather station (via Zigbee2MQTT) to HC3, ingests a Tuya Zigbee smoke sensor's battery level straight from Zigbee2MQTT (no HC3 involvement), controls Midea air conditioning units over LAN, stores time-series data in TimescaleDB (hot, 30 days), archives older data to Garage as Parquet (cold), and exposes a FastAPI query/processing API with a rule-based fact engine.

## Architecture

```
Fibaro HC3 (Lua QuickApp) ──MQTT:1884──▶ Mosquitto ──:1883──▶ Ingester ──▶ TimescaleDB ◀── FastAPI API
                                                                      │     (hot: 30d)         │
                                                                      │                    fact engine
                                                                      ▼
                                                                  Archiver ──▶ Garage
                                                              (daily export)   (cold: Parquet)

Zigbee2MQTT (main-cluster) ──MQTT──▶ Mosquitto ──▶ Weather Bridge ──HTTP──▶ HC3 (FibaroWeatherBridge QuickApp)
                                  │              └──▶ Ingester (direct Z2M path)
                                  │
                                  └─▶ Smoke Sensor (Z2M) ──▶ Ingester (battery only, direct Z2M path)

Midea AC units ◀──LAN (TCP 6444)──▶ Midea Bridge ◀──HTTP──▶ HC3 (QuickApp)
```

### Clusters

The two clusters are independent k3s installs with independent API servers — **not** a server + worker pair. Both have an `iot` namespace, and several service names exist in both, so always target the right one explicitly.

| Cluster        | `kubectl` context                   | API server                   | Node          | NodePort range                   |
|----------------|-------------------------------------|------------------------------|---------------|----------------------------------|
| main-cluster   | `main-cluster` (current by default) | `https://192.168.0.219:6443` | `main-node`   | stock `30000–32767` (308xx used) |
| backup-cluster | `backup-cluster`                    | `https://192.168.0.150:6443` | `backup-node` | extended (`61xxx` used)          |

**Cold-storage and DR work needs `--context backup-cluster`.** A NodePort in the 61xxx range is rejected outright by main-cluster. The two `iot-secrets` have drifted, so patch that Secret key-by-key rather than `kubectl apply -f k8s/secrets.yaml` — see `docs/garage-migration.md`.

### Kubernetes Services

Twelve services in namespace `iot` (all on main-cluster except Garage and the DB DR replica):

| Service        | Image                                                  | Ports                        | Cluster        | Depends On                  |
|----------------|--------------------------------------------------------|------------------------------|----------------|-----------------------------|
| mosquitto      | mariusstuparu/iot-platform_mosquitto:latest            | 1883 (anon), 1884 (password) | main-cluster   | —                           |
| timescaledb    | mariusstuparu/iot-platform_db:latest (pg17 + init.sql) | 5432                         | main-cluster   | —                           |
| garage         | dxflrs/garage:v2.3.0                                   | 3900 (S3 API), 3903 (admin)  | backup-cluster | —                           |
| ingester       | mariusstuparu/iot-platform_ingester:latest             | 9100 (metrics)               | main-cluster   | mosquitto, timescaledb      |
| api            | mariusstuparu/iot-platform_api:latest                  | 8000                         | main-cluster   | timescaledb                 |
| archiver       | mariusstuparu/iot-platform_archiver:latest             | 9100 (metrics)               | main-cluster   | timescaledb, garage         |
| weather-bridge | mariusstuparu/iot-platform_weather-bridge:latest       | 8090                         | main-cluster   | mosquitto                   |
| midea-bridge   | mariusstuparu/iot-platform_midea-bridge:latest         | 8001 (hostNetwork)           | main-cluster   | timescaledb                 |
| llm-analyst    | mariusstuparu/iot-platform_llm-analyst:latest          | 9100 (metrics)               | main-cluster   | timescaledb                 |
| tado-local     | mariusstuparu/iot-platform_tado-local:latest           | 4407 (hostNetwork)           | main-cluster   | —                           |
| ml-analyst     | mariusstuparu/iot-platform_ml-analyst:latest           | —                            | main-cluster   | timescaledb, garage         |
| mailer         | mariusstuparu/iot-platform_mailer:latest               | 9100 (metrics)               | main-cluster   | timescaledb                 |
| dashboard      | mariusstuparu/iot-platform_dashboard:latest            | 80                           | main-cluster   | api                         |

Because the clusters are separate, `archiver` and `ml-analyst` reach Garage over the LAN via node IP + NodePort (`192.168.0.150:61900`) rather than a ClusterIP — which is why the cold-storage Service carries a NodePort at all.

See `k8s/PORT-MAPPINGS.md` for the full NodePort reference.

### MQTT Topics

| Topic Pattern                       | QoS | Retained | Handler                                                                |
|-------------------------------------|-----|----------|------------------------------------------------------------------------|
| `fibaro/{deviceId}/{property}`      | 0   | No       | Sensor reading ingestion                                               |
| `fibaro/system/profile`             | 1   | Yes      | Active profile upsert                                                  |
| `fibaro/system/variables/{name}`    | 0   | No       | Global variable upsert                                                 |
| `zigbee2mqtt/ws90_weather_station`  | 0   | No       | Weather Bridge (MQTT→HTTP cache)                                       |
| `zigbee2mqtt/{smoke_friendly_name}` | 0   | No       | Smoke sensor battery: Ingester (direct Z2M, no HC3 involvement)        |

### Data Lifecycle

| Stage      | Storage     | Retention             | Format                             |
|------------|-------------|-----------------------|------------------------------------|
| Live       | TimescaleDB | 0–7 days              | Uncompressed rows                  |
| Warm       | TimescaleDB | 7–30 days             | Compressed chunks                  |
| Cold       | Garage       | 25 days+ (indefinite) | Parquet (zstd)                     |
| Aggregated | TimescaleDB | Indefinite            | sensor_hourly continuous aggregate |

The archiver runs daily (code default 01:00 UTC; deployed at 07:00 UTC via `ARCHIVE_SCHEDULE_HOUR`), exporting data older than 25 days to Garage. TimescaleDB's retention policy drops data at 30 days. The 5-day overlap is a safety buffer.

## Prerequisites

- Kubernetes cluster (kubectl configured)
- [just](https://github.com/casey/just) CLI for build/deploy automation
- Fibaro HC3 with firmware 5.x+ (for MQTT QuickApp)
- Zigbee2MQTT on the main-cluster node (for WS90 weather station and Zigbee smoke sensor)
- Midea AC units reachable on the local network (for Midea Bridge)

## Quick Start

```bash
# 1. Configure secrets
cp k8s/secrets.yaml.example k8s/secrets.yaml
# Edit k8s/secrets.yaml with your actual credentials

# 2. Bootstrap — apply namespace + secrets (first time only)
just bootstrap

# 3. Build, push, and deploy all services
just deploy-all

# 4. Verify
kubectl -n iot get pods                                              # All pods Running
kubectl -n iot port-forward svc/api 8000:8000 &
curl http://localhost:8000/health                                    # API health check
curl http://localhost:8000/docs                                      # OpenAPI documentation
```

### Common Operations

```bash
# Build, push, and deploy a single service (e.g. api)
just build-deploy api

# View logs
just logs ingester
just logs api
just logs archiver
just logs weather-bridge
just logs midea-bridge

# Show pod/svc/pvc status
just status

# Connect to database
kubectl -n iot exec -it statefulset/timescaledb -- psql -U iot_admin -d iot_sensors

# Test MQTT (from outside cluster via NodePort, password-protected)
mosquitto_pub -h <node-ip> -p 30803 -u <MOSQUITTO_USER> -P <MOSQUITTO_PASSWORD> -t fibaro/test -m '{"test": true}'

# Build and push db image for both arm64 and amd64
just build-push-db-multiarch

# Trigger manual archive run
kubectl -n iot rollout restart deployment/archiver

# List archived files in Garage (Garage CLI; or rclone/mc/aws against the S3 API)
kubectl --context backup-cluster -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage
rclone ls garage:iot-cold-storage/sensor_readings/
```

Run `just --list` to see all available commands.

## Monitoring

Prometheus and Grafana run in the `monitoring` namespace (via `kube-prometheus-stack` Helm chart).

| Service    | NodePort |
|------------|----------|
| Grafana    | 30807    |
| Prometheus | 30808    |

See `k8s/MONITORING.md` for the full setup guide including installation, dashboard recommendations, and resource tuning for the main-cluster node.

## Disaster Recovery

A `timescaledb-dr` replica runs on backup-cluster (`--context backup-cluster`), synced nightly at 02:00 UTC via a `pg_dump`/`pg_restore` CronJob. Being on a physically separate cluster is the point: it survives main-cluster failing. The DR replica is not in the live query path — it exists solely for recovery.

See `k8s/DB_DR.md` for the promotion procedure and sync verification commands.

## HC3 Setup

### FibaroMQTTBridge (Main Sensor Publisher)

1. Open HC3 web interface → Devices → Add QuickApp (Generic Device)
2. Paste contents of `fibaro/FibaroMQTTBridge.lua` into the QuickApp editor
3. Set QuickApp variables:
   - `mqttBroker`: Kubernetes node LAN IP
   - `mqttPort`: `1884`
   - `mqttUser` / `mqttPassword`: credentials from `secrets.yaml`
4. Save and activate the QuickApp

### FibaroWeatherBridge (WS90 Weather Station)

1. Add a new QuickApp using `fibaro/FibaroWeatherBridge.lua`
2. The QuickApp polls the Weather Bridge HTTP endpoint and creates 7 virtual sensor children
3. Set the `weatherBridgeUrl` variable to the Weather Bridge service address

### FibaroTadoThermostatIntegration

1. Add a new QuickApp using `fibaro/FibaroTadoThermostatIntegration.lua`
2. Uses OAuth2 Device Code Grant against the Tado V3+ API; creates child devices per zone

### FibaroTuyaIntegration

1. Add a new QuickApp using `fibaro/FibaroTuyaIntegration.lua`
2. Communicates with Tuya Cloud API using HMAC-SHA256 signing; manages Tuya Zigbee Gateway sub-devices

## API Endpoints

| Method | Path                  | Description                                                         |
|--------|-----------------------|---------------------------------------------------------------------|
| GET    | `/health`             | DB + MQTT check (200 or 503)                                        |
| GET    | `/devices`            | List all devices                                                    |
| GET    | `/devices/{id}`       | Device detail + latest readings (DISTINCT ON property)              |
| GET    | `/readings`           | Query readings (filters: device_id, property, from, to, limit)      |
| GET    | `/readings/latest`    | Latest reading per device (DISTINCT ON device_id)                   |
| GET    | `/facts`              | Query facts (filters: device_id, fact_type, from, to, limit)        |
| GET    | `/aggregates/hourly`  | Query sensor_hourly view                                            |

Full OpenAPI docs: accessible via `kubectl -n iot port-forward svc/api 8000:8000`, then `http://localhost:8000/docs`.

## Database Schema

Defined in `db/init.sql`. Tables:

- **devices** — device registry, upserted on first reading
- **sensor_readings** — hypertable, compressed after 7 days, retained 30 days (hot storage)
- **facts** — hypertable with composite PK `(time, id)`, retained 90 days
- **sensor_hourly** — continuous aggregate (materialized view, hourly averages, indefinite)
- **profiles** — HC3 active profile tracking (profile_id, profile_name, active, last_seen)
- **global_variables** — HC3 global variable values (name PK, value, read_only, last_seen)
- **ingestion_errors** — error log for debugging

## Cold Storage Layout (Garage)

Bucket: `iot-cold-storage` (configurable via `STORAGE_BUCKET` — see the naming note in Environment Variables)

```
iot-cold-storage/
├── sensor_readings/
│   └── YYYY/MM/DD/data.parquet       # One Parquet file per day
└── facts/
    └── YYYY/MM/DD/data.parquet
```

Parquet files use zstd compression. Schema matches the DB columns. JSONB (`metadata`) is stored as a JSON text column in Parquet.

Garage has no web console. Browse objects with `rclone ls garage:iot-cold-storage`, `mc`, or `aws s3 ls`, or inspect via `kubectl --context backup-cluster -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage`.

## Fact Engine

The API runs a configurable rule engine (`api/app/rules.yml`) that evaluates sensor readings every 30 seconds (configurable via `FACT_ENGINE_INTERVAL`) and creates facts. Rules support hot-reload — edit the YAML file and changes take effect within the next cycle without a restart.

### Adding a New Fact Rule

Edit `api/app/rules.yml`. Structure:

```yaml
- name: rule_name
  fact_type: fact_type_string
  description: "{device_name}: {property} = {value}"
  cooldown_seconds: 300
  condition:
    property: sensor_property_name
    device_type: com.fibaro.xxx    # optional
    operator: gt|lt|eq|neq|any
    threshold: 30.0                # not needed for "any"
    value_field: value_num|value_text
```

## Supported Device Types

Z-Wave sensors, Fibaro motion/door/window/flood sensors, Fibaro smart sockets/wall plugs (FGWP102), Philips Hue lights (via HC3 bridge plugin), Sonos players, Tado thermostats (via HC3 QuickApp), Danfoss thermostats, Tuya Zigbee gateway sub-devices, generic HVAC devices, Ecowitt WS90 weather station (via Zigbee2MQTT + Weather Bridge), Tuya Zigbee smoke sensor battery (via Zigbee2MQTT, direct DB ingestion only — no HC3 involvement), and Midea air conditioning units (via LAN + Midea Bridge).

## Adding a New Device Type

1. Add type string to `SUPPORTED_TYPES` in `fibaro/FibaroMQTTBridge.lua`
2. Add any new properties to `TRACKED_PROPERTIES` in the same file
3. Add unit mapping in `onDevicePropertyUpdated` if applicable
4. Add the device type to `ingester/src/battery_poller.py` if it has battery properties to track
5. Optionally add a fact rule in `api/app/rules.yml`

## Adding a New API Endpoint

1. Create or edit a router in `api/app/routers/`
2. Add Pydantic response schema in `api/app/schemas/` if needed
3. Register the router in `api/app/main.py` via `app.include_router()`
4. Use `db: AsyncSession = Depends(get_db)` for database access

## Environment Variables

Configured as Kubernetes Secrets in `k8s/secrets.yaml` (template in `secrets.yaml.example`). Key variables:

| Variable                        | Used By                  | Description                                                             |
|---------------------------------|--------------------------|-------------------------------------------------------------------------|
| `POSTGRES_USER/PASSWORD/DB`     | ingester, archiver       | TimescaleDB credentials                                                 |
| `DATABASE_URL`                  | api                      | Full asyncpg DSN (`postgresql+asyncpg://...`)                           |
| `HC3_HOST/USER/PASSWORD`        | ingester                 | Fibaro HC3 credentials for scheduled battery polling                    |
| `MQTT_BROKER/PORT`              | ingester, weather-bridge | MQTT broker hostname and port                                           |
| `MOSQUITTO_USER/PASSWORD`       | mosquitto                | External listener auth (auto-generates passwd file)                     |
| `FACT_ENGINE_INTERVAL`          | api                      | Seconds between fact engine cycles (default 30)                         |
| `RULES_FILE`                    | api                      | Path to rules YAML inside container                                     |
| `STORAGE_ENDPOINT`              | archiver, ml-analyst     | Cold-storage endpoint; cross-cluster, so node IP + NodePort (`192.168.0.150:61900`) |
| `STORAGE_ACCESS_KEY/SECRET_KEY` | archiver, ml-analyst     | Garage S3 Key ID / Secret key (from `garage key create`)                |
| `STORAGE_SECURE`                | archiver, ml-analyst     | Whether to use TLS for the cold-storage connection (default false)      |
| `STORAGE_REGION`                | archiver, ml-analyst     | SigV4 signing region; must match Garage's `s3_region` (default `garage`) — not optional, see note below |
| `STORAGE_BUCKET`                | archiver, ml-analyst     | Cold storage bucket name (default `iot-cold-storage`)                   |
| `GARAGE_RPC_SECRET`             | garage                   | Inter-node RPC secret (32-byte hex; required even single-node)           |
| `GARAGE_METRICS_TOKEN`          | garage                   | Bearer token gating `/metrics` on the admin port                         |
| `ARCHIVE_AFTER_DAYS`            | archiver                 | Archive data older than N days (default 25, must be < 30 day retention) |
| `ARCHIVE_SCHEDULE_HOUR`         | archiver                 | UTC hour for daily archive run (code default 1, deployed at 7)          |
| `HTTP_PORT`                     | weather-bridge           | Weather Bridge listen port (default 8090)                               |
| `SMOKE_Z2M_DEVICE`              | ingester                 | Zigbee2MQTT smoke sensor friendly name (e.g. `smoke_sensor`) — battery-only ingestion |
| `MIDEA_DEVICES`                 | midea-bridge             | JSON array of Midea AC device configs (id, ip, port, token, key)        |
| `MIDEA_POLL_INTERVAL`           | midea-bridge             | Seconds between polls (default 30, reserved for future use)             |
| `HOST` / `PORT`                 | midea-bridge             | Midea Bridge listen address (default `0.0.0.0:8001`)                    |

> **Why the cold-storage variables are named `STORAGE_*` and not after the backend:** the backend is Garage (S3-compatible, AGPLv3), which replaced MinIO after its community repo was archived. The variables were called `MINIO_*` until 2026-08-02; they are now backend-agnostic so the next swap is a value change, not a rename. The pip dependency and import are still `minio` — that package is a *generic* S3 client, not a MinIO-only one.
>
> **`STORAGE_REGION` is not cosmetic.** SigV4 binds the region into the signed credential scope, so it must match Garage's `s3_region` (`garage`). Left unset, the SDK signs with `us-east-1` and every request fails with `AuthorizationHeaderMalformed` — which is exactly what broke archiving for a day after the migration.

## License

Released under the [MIT License](LICENSE).

This repository contains only this project's own code and configuration. Third-party
components are used as separate, unmodified services or as dependencies under their own
licenses — notably [Garage](https://git.deuxfleurs.fr/Deuxfleurs/garage) (AGPL-3.0),
[Zigbee2MQTT](https://github.com/Koenkk/zigbee2mqtt) (GPL-3.0),
[TimescaleDB](https://github.com/timescale/timescaledb) (Apache-2.0 core + Timescale
License for compression and continuous aggregates),
[TadoLocal](https://github.com/AmpScm/TadoLocal) (Apache-2.0) and
[msmart-ng](https://pypi.org/project/msmart-ng/) (MIT).

This is a personal home-automation project. It is not affiliated with, endorsed by or
supported by Fibaro/Nice, tado°, Midea, Tuya, Ecowitt, Sonoff/ITEAD or any other
manufacturer named here; their names are used only to identify compatible hardware.
