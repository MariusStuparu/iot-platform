# IoT Sensor Platform

A containerized IoT sensor platform deployed across **two separate single-node k3s clusters**: `main-cluster` runs the platform, and `backup-cluster` hosts Garage cold storage and a disaster-recovery TimescaleDB clone.

What it does:

- **Collects data from a Fibaro HC3 smart home hub over MQTT.** That is the only live path; a daily HC3 REST poll backfills battery levels.
- **Ingests Zigbee2MQTT devices directly:** an Ecowitt WS90 weather station, Sonoff smart plugs and, optionally, a smoke sensor's battery level.
- **Bridges tado° thermostats and Midea air conditioners to the HC3**, over local HomeKit and the Midea LAN protocol.
- **Stores data in two tiers:** time series in TimescaleDB (hot, 30 days), with older data archived to Garage as Parquet (cold).
- **Serves a FastAPI query API** with a rule-based fact engine.
- **Analyses the data:**
  - ml-analyst runs anomaly detection, forecasts and room thermal performance;
  - llm-analyst is an on-CPU LLM that narrates the results.
- **Reports** through a daily/monthly email digest and a small web dashboard.

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the full design, protocol inventory and integration patterns.

## Architecture

```
Fibaro HC3 (Lua QuickApp) ──MQTT:1884──▶ Mosquitto ──:1883──▶ Ingester ──▶ TimescaleDB ◀── FastAPI API ◀── dashboard
                                                                      │     (hot: 30d)         │
                                                                      │                    fact engine
                                                                      ▼
                                                                  Archiver ──▶ Garage (backup-cluster)
                                                              (daily export)   (cold: Parquet)

Zigbee2MQTT ──MQTT──▶ Mosquitto ──▶ Weather Bridge ──HTTP──▶ HC3 (FibaroWeatherBridge QuickApp)
                          │              └──▶ Ingester (direct Z2M path)
                          ├─▶ Sonoff smart plugs ──▶ Ingester (change-only, on the plugs' HC3 device ids)
                          └─▶ Smoke sensor ──▶ Ingester (battery only, optional)

Midea AC units ◀──LAN (TCP 6444)──▶ Midea Bridge ◀──HTTP──▶ HC3 (QuickApp)
tado° bridge ◀──HomeKit──▶ tado-local ◀──HTTP──▶ HC3 (QuickApp) + Ingester (/zones)

TimescaleDB ──▶ ml-analyst / llm-analyst ──▶ facts ──▶ mailer (SMTP) + HC3 (FibaroLlmInsightsBridge)
```

### Clusters

The two clusters are independent k3s installs with independent API servers — **not** a server + worker pair. Both have an `iot` namespace, and several service names exist in both, so always target the right one explicitly.

| Cluster        | `kubectl` context                   | API server                   | Node          | NodePort range                   |
|----------------|-------------------------------------|------------------------------|---------------|----------------------------------|
| main-cluster   | `main-cluster` (current by default) | `https://192.168.0.219:6443` | `main-node`   | stock `30000–32767` (308xx used) |
| backup-cluster | `backup-cluster`                    | `https://192.168.0.150:6443` | `backup-node` | extended (`61xxx` used)          |

**Cold-storage and DR work needs `--context backup-cluster`.** A NodePort in the 61xxx range is rejected outright by main-cluster.

The two clusters' `iot-secrets` have drifted apart. Patch that Secret key by key; do not run `kubectl apply -f k8s/secrets.yaml` against backup-cluster.

### Kubernetes Services

Thirteen services in namespace `iot`, plus the DR replica:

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
| tado-local     | mariusstuparu/iot-platform_tado-local:latest           | 4407                         | main-cluster   | —                           |
| llm-analyst    | mariusstuparu/iot-platform_llm-analyst:latest          | 9100 (metrics)               | main-cluster   | timescaledb                 |
| ml-analyst     | mariusstuparu/iot-platform_ml-analyst:latest           | —                            | main-cluster   | timescaledb, garage         |
| mailer         | mariusstuparu/iot-platform_mailer:latest               | 9100 (metrics)               | main-cluster   | timescaledb                 |
| dashboard      | mariusstuparu/iot-platform_dashboard:latest            | 80                           | main-cluster   | api                         |
| timescaledb-dr | mariusstuparu/iot-platform_db:latest                   | 5432                         | backup-cluster | — (synced by `db-dr-sync`)  |

Because the clusters are separate, `archiver` and `ml-analyst` reach Garage over the LAN via node IP + NodePort (`192.168.0.150:61900`) rather than a ClusterIP — which is why the cold-storage Service carries a NodePort at all.

See `k8s/PORT-MAPPINGS.md` for the full NodePort reference.

### MQTT Topics

| Topic Pattern                                     | QoS | Retained | Handler                                                  |
|---------------------------------------------------|-----|----------|----------------------------------------------------------|
| `fibaro/devices/{deviceId}/properties/{property}` | 0   | No       | Sensor reading ingestion                                 |
| `fibaro/system/profile`                           | 1   | Yes      | Active profile upsert                                    |
| `fibaro/system/variables/{name}`                  | 0   | No       | Global variable upsert                                   |
| `fibaro/status/heartbeat`, `fibaro/status/connection` | 1 | conn. only | HC3 bridge liveness (connection topic is also the LWT) |
| `zigbee2mqtt/ws90_weather_station`                | —   | —        | Weather Bridge (MQTT→HTTP cache) + Ingester              |
| `zigbee2mqtt/{plug_friendly_name}`                | —   | —        | Smart plug power/energy/state/current/voltage: Ingester  |
| `zigbee2mqtt/{smoke_friendly_name}`               | —   | —        | Smoke sensor battery: Ingester (optional)                |

### Data Lifecycle

| Stage      | Storage     | Retention             | Format                                   |
|------------|-------------|-----------------------|------------------------------------------|
| Live       | TimescaleDB | 0–7 days              | Uncompressed rows                        |
| Warm       | TimescaleDB | 7–30 days             | Compressed chunks                        |
| Cold       | Garage      | 25 days+ (indefinite) | Parquet (zstd)                           |
| Aggregated | TimescaleDB | Indefinite            | Continuous aggregates (see Database Schema) |

The archiver runs daily (code default 01:00 UTC; deployed at 07:00 UTC via `ARCHIVE_SCHEDULE_HOUR`), exporting data older than 25 days to Garage. TimescaleDB's retention policy drops data at 30 days. The 5-day overlap is a safety buffer.

## Prerequisites

- Kubernetes cluster (kubectl configured)
- [just](https://github.com/casey/just) CLI for build/deploy automation
- Fibaro HC3 with firmware 5.x+ (for MQTT QuickApp)
- Zigbee2MQTT on the main-cluster node (for the WS90 weather station, smart plugs and smoke sensor)
- Midea AC units reachable on the local network (for Midea Bridge)
- A tado° Internet Bridge on the LAN (for tado-local)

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
just logs llm-analyst
just logs mailer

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

# Run the offline HC3 Lua harnesses (needs a local `lua`)
just test-lua
```

Run `just --list` to see all available commands.

## Monitoring

Prometheus and Grafana run in the `monitoring` namespace on main-cluster (via the `kube-prometheus-stack` Helm chart). AlertManager is disabled, and alerts go out by email through Grafana unified alerting (`k8s/grafana-alerts.yaml`).

| Service    | NodePort |
|------------|----------|
| Grafana    | 30807    |
| Prometheus | 30808    |
| Dashboard  | 30880    |

See `k8s/MONITORING.md` for the full setup guide, including installation, dashboard recommendations and resource tuning for the main-cluster node.

## Disaster Recovery

A `timescaledb-dr` replica runs on backup-cluster (`--context backup-cluster`). A `pg_dump`/`pg_restore` CronJob (`db-dr-sync`) syncs it daily at 07:00 UTC.

Being on a physically separate cluster is the point: it survives main-cluster failing. The replica is not in the live query path — it exists solely for recovery.

See `k8s/DB_DR.md` for the promotion procedure and sync verification commands.

## HC3 Setup

Each script in `fibaro/` is pasted into the HC3 web UI. QuickApps go under Devices → Add QuickApp (Generic Device); scenes go into a Lua scene.

| Script                            | Kind     | QuickApp variables                                                    |
|-----------------------------------|----------|-----------------------------------------------------------------------|
| `FibaroMQTTBridge`                | QuickApp | `mqttBroker` (node LAN IP), `mqttPort` (`1884`), `mqttUser`, `mqttPassword`, `pollInterval` |
| `FibaroWeatherBridge`             | QuickApp | `weathrBridgeUrl` (sic — that is the variable name the code reads), `pollInterval` |
| `FibaroTadoThermostatIntegration` | QuickApp | `tadoLocalUrl` (tado-local, e.g. `http://<node-ip>:30805`), `pollInterval` |
| `FibaroMideaIntegration`          | QuickApp | `bridgeUrl` (Midea Bridge), `deviceId`, `pollInterval`                |
| `FibaroLlmInsightsBridge`         | QuickApp | `apiBaseUrl` (API, e.g. `http://<node-ip>:30800`), `rooms`, `pollInterval` |
| `FibaroAutoCooling`               | Scene    | Configured through `AC_*` global variables                            |
| `FibaroHomePresence`              | Scene    | `PEOPLE` table at the top of the script; geofence triggers in the scene's conditions |

What each one does:

- **`FibaroMQTTBridge`:** the main sensor publisher. It polls the HC3's own devices and publishes property changes plus profile/variable state to Mosquitto.
- **`FibaroWeatherBridge`:** polls the Weather Bridge and keeps WS90 child sensors up to date.
- **`FibaroTadoThermostatIntegration`:** discovers zones from tado-local and creates temperature, humidity and setpoint children per zone. Setpoint changes are posted back to tado-local.
- **`FibaroMideaIntegration`:** exposes each A/C unit as a thermostat-like child and sends commands to the Midea Bridge.
- **`FibaroLlmInsightsBridge`:** mirrors the latest LLM insights into child devices and global variables.
- **`FibaroAutoCooling`:** duty-cycles the A/C with a run window and cooldown, and stops it when the door opens.
- **`FibaroHomePresence`:** turns geofence enter/leave events into per-person presence variables, push notifications and home/away/night profile switches.

## API Endpoints

| Method | Path                                                | Description                                                    |
|--------|-----------------------------------------------------|----------------------------------------------------------------|
| GET    | `/health`                                           | DB + MQTT check (200 or 503)                                   |
| GET    | `/devices`                                          | List all devices                                               |
| GET    | `/devices/{id}`                                     | Device detail + latest readings (DISTINCT ON property)         |
| GET    | `/readings`                                         | Query readings (filters: device_id, property, from, to, limit) |
| GET    | `/readings/latest`                                  | Latest reading per device (DISTINCT ON device_id)              |
| GET    | `/facts`                                            | Query facts (filters: device_id, fact_type, from, to, limit)   |
| GET    | `/aggregates/hourly/from/{from_date}/limit/{limit}` | Every hourly continuous aggregate from a date                  |
| GET    | `/insights/llm`, `/insights/llm/types`, `/insights/llm/summary` | LLM insights (used by the HC3 bridge and dashboard) |

Full OpenAPI docs: accessible via `kubectl -n iot port-forward svc/api 8000:8000`, then `http://localhost:8000/docs`.

## Database Schema

Defined in `db/init.sql`, evolved by Alembic.

**Tables:**

- **devices** — device registry, upserted on every write path
- **sensor_readings** — hypertable, compressed after 7 days, retained 30 days (hot storage)
- **facts** — hypertable with composite PK `(time, id)`, retained 90 days
- **profiles** — HC3 active profile tracking (profile_id, profile_name, active, last_seen)
- **global_variables** — HC3 global variable values (name PK, value, read_only, last_seen)
- **ingestion_errors** — error log for debugging
- **llm_ab_runs** — every LLM analysis run, for comparing models, latency and NO_INSIGHT rate
- **mailer_sent_reports** — mailer de-duplication (created by the mailer itself)

**Continuous aggregates** (hourly, indefinite):

- `temp_hour_avg`, `humid_hourly`, `exterior_sensors`, `wind_direction_hourly`
- `motion_hourly`, `hue_lights_hourly`, `batteries_drain`
- `plug_power_hourly`, `plug_energy_hourly`, `plug_current_hourly`, `plug_voltage_hourly`

## Cold Storage Layout (Garage)

Bucket: `iot-cold-storage` (configurable via `STORAGE_BUCKET` — see the naming note in Environment Variables)

```
iot-cold-storage/
├── sensor_readings/
│   └── YYYY/MM/DD/data.parquet       # One Parquet file per day
├── facts/
│   └── YYYY/MM/DD/data.parquet
└── ml-models/…                       # Trained models, loaded by ml-analyst
```

Parquet files use zstd compression. Schema matches the DB columns. JSONB (`metadata`) is stored as a JSON text column in Parquet.

Garage has no web console. To browse objects, use any of:

- `rclone ls garage:iot-cold-storage`, `mc`, or `aws s3 ls`;
- `kubectl --context backup-cluster -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage`.

## Fact Engine

The API runs a configurable rule engine (`api/app/rules.yml`). Every 30 seconds (configurable via `FACT_ENGINE_INTERVAL`) it evaluates each rule against a continuous aggregate or table and creates facts.

Rules support hot-reload: edit the YAML file and changes take effect within the next cycle, without a restart.

### Adding a New Fact Rule

Add an entry under `rules:` in `api/app/rules.yml`:

```yaml
rules:
  - name: rule_name
    fact_type: fact_type_string
    source: temp_hour_avg           # temp_hour_avg | exterior_sensors | motion_hourly | hue_lights_hourly |
                                    # batteries_drain | ingestion_errors | sensor_readings
    lookback_seconds: 10800         # how far back to look in the source
    description: "{device_name} ({room_name}): max temperature {max_value:.1f}°C"
    cooldown_seconds: 3600          # per-device
    condition:
      column: max_value             # a column of the chosen source; not needed for "any"
      operator: gt                  # gt | lt | eq | neq | any
      threshold: 27.0               # not needed for "any"
```

Each source allows only its own columns; see `ALLOWED_SOURCES` in `api/app/services/fact_engine.py`.

## Supported Device Types

- **Through the HC3:**
  - Z-Wave sensors;
  - Fibaro motion/door/window/flood sensors;
  - Fibaro smart sockets/wall plugs (FGWP102);
  - Philips Hue lights (via the HC3 bridge plugin);
  - Sonos players;
  - tado° thermostats (via tado-local + QuickApp);
  - Danfoss thermostats;
  - generic HVAC devices;
  - Midea air conditioning units (via LAN + Midea Bridge).
- **Directly through Zigbee2MQTT:**
  - the Ecowitt WS90 weather station (also mirrored to the HC3 via the Weather Bridge);
  - Sonoff smart plugs;
  - a Zigbee smoke sensor's battery level.

The full HC3 list is `SUPPORTED_TYPES` in `fibaro/FibaroMQTTBridge.lua`.

## Adding a New Device Type

1. Add the type string to `SUPPORTED_TYPES` in `fibaro/FibaroMQTTBridge.lua`.
2. Add any new properties to `TRACKED_PROPERTIES` in the same file.
3. Add a unit mapping in `onDevicePropertyUpdated` if applicable.
4. No Python change is needed. Ingestion is type-agnostic: `normalize_mqtt()` stores anything the QuickApp publishes.
5. Optionally, add a fact rule in `api/app/rules.yml`.

Zigbee2MQTT devices that bypass the HC3 need a mapping in the ingester instead (`ingester/src/models.py`, `mqtt_client.py`). See [`ARCHITECTURE.md`](ARCHITECTURE.md) § Adding new hardware.

## Adding a New API Endpoint

1. Create or edit a router in `api/app/routers/`
2. Add Pydantic response schema in `api/app/schemas/` if needed
3. Register the router in `api/app/main.py` via `app.include_router()`
4. Use `db: AsyncSession = Depends(get_db)` for database access

## Environment Variables

Configured as Kubernetes Secrets in `k8s/secrets.yaml` (template in `secrets.yaml.example`; a few non-secret values are plain env in the manifests). Key variables:

| Variable                        | Used By                  | Description                                                             |
|---------------------------------|--------------------------|-------------------------------------------------------------------------|
| `POSTGRES_USER/PASSWORD/DB`     | ingester, archiver, midea-bridge, analysts, mailer | TimescaleDB credentials                       |
| `DATABASE_URL`                  | api                      | Full asyncpg DSN (`postgresql+asyncpg://...`)                           |
| `HC3_HOST/USER/PASSWORD`        | ingester                 | Fibaro HC3 credentials for the daily battery poll                       |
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
| `SMOKE_Z2M_DEVICE`              | ingester                 | Zigbee2MQTT smoke sensor friendly name — battery-only ingestion; empty disables it |
| `Z2M_PLUGS`                     | ingester                 | JSON array of Zigbee2MQTT smart plugs mapped onto their existing HC3 device ids |
| `TADO_LOCAL_URL` / `TADO_ZONES` | ingester                 | tado-local base URL and zone → HC3 device-id mapping (empty URL disables the poller) |
| `MIDEA_DEVICES`                 | midea-bridge             | JSON array of Midea AC device configs (id, ip, port, token, key, optional HC3 mapping) |
| `MIDEA_POLL_INTERVAL`           | midea-bridge             | Seconds between state polls (default 30); sets how quickly A/C start/stop facts are detected |
| `HOST` / `PORT`                 | midea-bridge             | Midea Bridge listen address (default `0.0.0.0:8001`)                    |
| `MODEL_PATH` / `MODEL_THREADS`  | llm-analyst              | GGUF model on the PVC; llama.cpp thread count (must leave headroom under the CPU limit) |
| `CLAUDE_ENABLED`                | llm-analyst              | Enables the Claude shadow A/B arm (`0` by default)                      |
| `SMTP_HOST/USER/PASSWORD/FROM`, `MAIL_TO` | mailer         | SMTP credentials (`SMTP_HOST` is `host:port`) and recipients            |
| `MAIL_TZ`                       | mailer                   | Timezone for send times and monthly boundaries                          |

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
