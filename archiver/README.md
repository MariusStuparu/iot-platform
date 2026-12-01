# Archiver

Cold storage exporter that moves aging sensor data from TimescaleDB to Garage as Parquet files.

## How It Fits

```
TimescaleDB ──▶ Archiver ──▶ Garage (Parquet, zstd)
 (hot: 30d)     (daily)      (cold: indefinite)
```

The archiver runs daily (code default 01:00 UTC; deployed at 07:00 UTC via `ARCHIVE_SCHEDULE_HOUR`), exporting data older than 25 days to Garage. TimescaleDB's retention policy drops data at 30 days. The 5-day overlap is a safety buffer ensuring no data is lost.

## Data Lifecycle

| Stage | Storage | Retention | Format |
|-------|---------|-----------|--------|
| Live | TimescaleDB | 0-7 days | Uncompressed rows |
| Warm | TimescaleDB | 7-30 days | Compressed chunks |
| Cold | Garage | 25 days+ (indefinite) | Parquet (zstd) |

## Garage Layout

```
iot-cold-storage/
├── sensor_readings/
│   └── YYYY/MM/DD/data.parquet
└── facts/
    └── YYYY/MM/DD/data.parquet
```

Parquet files use zstd compression. JSONB columns (`metadata`) are stored as JSON text in Parquet.

## Source Structure

```
archiver/
├── Dockerfile
├── pyproject.toml
└── src/
    ├── config.py    # pydantic-settings: postgres + cold storage + schedule config
    ├── storage.py   # Garage client, bucket init, upload_parquet
    ├── exporter.py  # Query DB → Parquet → Garage (per-table, per-day)
    ├── metrics.py   # Prometheus counters/gauges: runs, errors, last_run_timestamp
    └── main.py      # Scheduler: run on startup + daily at ARCHIVE_SCHEDULE_HOUR; exposes :9100
```

## Configuration

| Env Var | Default | Description |
|---------|---------|-------------|
| `POSTGRES_USER` | — | TimescaleDB username |
| `POSTGRES_PASSWORD` | — | TimescaleDB password |
| `POSTGRES_DB` | — | TimescaleDB database name |
| `STORAGE_ENDPOINT` | — | Garage service endpoint |
| `STORAGE_ACCESS_KEY` | — | Garage credentials |
| `STORAGE_SECRET_KEY` | — | Garage credentials |
| `STORAGE_SECURE` | `false` | Use TLS for Garage connection |
| `STORAGE_BUCKET` | `iot-cold-storage` | Cold storage bucket name |
| `ARCHIVE_AFTER_DAYS` | `25` | Archive data older than N days (must be < 30) |
| `ARCHIVE_SCHEDULE_HOUR` | `1` | UTC hour for daily archive run (deployed at `7`) |

## Monitoring

Prometheus metrics are exposed on port `9100` (scraped by the `archiver-metrics` Service and a `ServiceMonitor`):

| Metric | Type | Description |
|--------|------|-------------|
| `archiver_runs_total` | Counter | Total archive runs attempted |
| `archiver_run_errors_total` | Counter | Total failed archive runs |
| `archiver_last_run_timestamp_seconds` | Gauge | Unix timestamp of the last successful run |

Alerting rules in `k8s/prometheus-rules.yaml` and `k8s/grafana-alerts.yaml` fire when:
- Garage pod is not ready for >2 minutes (`GarageDown` / critical)
- No successful archive run in >25 hours (`ArchiverStale` / warning)
- An archive run failed in the last 2 hours (`ArchiverRunFailed` / critical)

## Key Design Decisions

- **Idempotent** — checks Garage for existing objects before uploading; safe to re-run.
- **Raw asyncpg** (no ORM) — read-only export workload.
- **DSN built from individual `POSTGRES_*` env vars**, like the ingester.
- **Per-table, per-day export** — one Parquet file per table per day.
- **`strategy: Recreate`** in k8s — avoids two archiver instances running simultaneously.

## Dependencies

asyncpg, minio, pyarrow, pydantic-settings, structlog

## Build & Deploy

```bash
just build-deploy archiver
just logs archiver

# Trigger a manual archive run
kubectl -n iot rollout restart deployment/archiver

# List archived files (Garage CLI; or use rclone/mc/aws against the S3 API)
kubectl -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage
rclone ls garage:iot-cold-storage/sensor_readings/
```

Depends on: **timescaledb**, **garage**
