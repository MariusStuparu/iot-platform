# IoT Sensor Platform - Project Overview

## Purpose
A containerized IoT sensor platform deployed via k3s across **two separate single-node clusters** (Raspberry Pi 5 `rpi5-server`, and QNAP TS-453B `beehive` via `--context default`). Collects sensor data from a Fibaro HC3 smart home hub via MQTT (the sole live path; a daily HC3 REST poll backfills battery levels only), bridges weather stations and Zigbee devices, archives time-series data to Garage (S3-compatible object storage), and exposes a FastAPI query/processing API.

## Tech Stack
- **Python 3.14**, async throughout
- **FastAPI** — query/processing API with Pydantic models
- **TimescaleDB** (PostgreSQL 17) — hot storage (30 days)
- **Garage** — cold storage, S3-compatible (Parquet with zstd); config vars are named `STORAGE_*`
- **Kubernetes (k3s)** — TWO separate single-node clusters (Pi 5 + QNAP), not a server/worker pair
- **MQTT** (Mosquitto) — event bus
- **SQLAlchemy 2.0** (async) — API ORM
- **asyncpg** — ingester/archiver (raw, lightweight)
- **Alembic** — schema migrations
- **structlog** — structured logging
- **pydantic-settings** — config management

## Key Services
1. **ingester** — MQTT subscriber (sole live path) + daily HC3 REST poll for battery levels only; raw asyncpg writes
2. **api** — FastAPI, SQLAlchemy ORM, fact engine (YAML rules, hot-reload)
3. **archiver** — daily Parquet export to Garage cold storage
4. **weather-bridge** — Zigbee2MQTT → HTTP cache for HC3 (HC3's MQTT lib can only publish, not subscribe)
5. **midea-bridge** — AC LAN control bridge; writes `ac_started`/`ac_stopped` facts directly, bypassing the fact engine
6. **mosquitto** — MQTT broker
7. **timescaledb** — time-series DB
8. **garage** — S3-compatible object storage (**beehive cluster**)
9. **llm-analyst** — on-cluster LLM (Qwen3-4B Instruct 2507 Q4_K_M); shadow A/B against Claude Haiku 4.5 logged to `llm_ab_runs`
10. **ml-analyst** — Isolation Forest anomaly detection; loads models from Garage
11. **tado-local** — local HomeKit bridge for Tado (replaces Tado Cloud)
12. **dashboard** — SolidJS + Vite UI served by nginx

## Cold Storage Naming
Every cold-storage env var and settings field is **`STORAGE_*` / `storage_*`** — backend-agnostic
by design (renamed from `MINIO_*` on 2026-08-02, after the backend moved MinIO → Garage).
The pip dependency and import are still `minio`: that package is a *generic* S3 client, not a
MinIO-only one. Do not "fix" the import to match the variable names.

`STORAGE_REGION` must be `garage` — SigV4 binds the region into the signed credential scope,
so an unset region signs with `us-east-1` and every request fails `AuthorizationHeaderMalformed`.

Because the clusters are separate, `archiver` and `ml-analyst` reach Garage over the **LAN by
node IP + NodePort** (`192.168.0.150:61900`), never by ClusterIP.
