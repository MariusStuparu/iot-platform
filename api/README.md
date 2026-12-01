# API

FastAPI query and processing API with a rule-based fact engine for the IoT sensor platform.

## How It Fits

```
TimescaleDB ◀──▶ FastAPI API
                    │
                fact engine (YAML rules, hot-reload)
```

The API provides read access to sensor data, devices, facts, and hourly aggregates. A background fact engine evaluates YAML-defined rules against recent readings and writes derived facts.

## Endpoints

| Method | Path               | Description                                                    |
|--------|--------------------|----------------------------------------------------------------|
| GET    | `/health`          | DB + MQTT TCP check (200 or 503)                               |
| GET    | `/devices`         | List all devices                                               |
| GET    | `/devices/{id}`    | Device detail + latest readings (`DISTINCT ON property`)       |
| GET    | `/readings`        | Query readings (filters: device_id, property, from, to, limit) |
| GET    | `/readings/latest` | Latest reading per device (`DISTINCT ON device_id`)            |
| GET    | `/facts`           | Query facts (filters: device_id, fact_type, from, to, limit)   |

OpenAPI docs at `/docs` when the service is running.

## Source Structure

```
api/
├── Dockerfile              # Runs: alembic upgrade head && uvicorn
├── alembic.ini
├── alembic/
│   ├── env.py              # Async migrations, filters _timescaledb schemas
│   └── versions/
│       ├── 001_initial_stamp.py
│       ├── 002_add_profiles_variables_scenes.py
│       ├── 003_add_ingestion_errors_id.py
│       ├── 004_drop_scenes.py
│       └── 005_enable_realtime_aggregates.py
└── app/
    ├── config.py            # Settings: database_url, mqtt_broker, rules_file
    ├── database.py          # create_async_engine, async_sessionmaker, get_db dependency
    ├── main.py              # FastAPI factory with lifespan (init_db, fact engine task)
    ├── models/
    │   ├── __init__.py      # Base declarative, imports all models
    │   ├── device.py        # Device ORM
    │   ├── reading.py       # SensorReading (composite PK workaround)
    │   ├── fact.py          # Fact (metadata_ alias, composite PK time+id)
    │   ├── sensor_hourly.py # SensorHourly read-only view (_ViewBase)
    │   └── profile.py       # Profile ORM
    ├── schemas/             # Pydantic response models (from_attributes=True)
    ├── routers/
    │   ├── health.py        # 503 when degraded (K8s probes)
    │   ├── devices.py
    │   ├── readings.py
    │   └── facts.py
    └── services/
        └── fact_engine.py   # YAML hot-reload, parameterized SQL, per-device cooldown
```

## Configuration

| Env Var                | Description                                     |
|------------------------|-------------------------------------------------|
| `DATABASE_URL`         | Full asyncpg DSN (`postgresql+asyncpg://...`)   |
| `MQTT_BROKER`          | Mosquitto hostname (used by health check)       |
| `FACT_ENGINE_INTERVAL` | Seconds between fact engine cycles (default 30) |
| `RULES_FILE`           | Path to `rules.yml` inside container            |

## Key Design Decisions

- **SQLAlchemy 2.0 async** for query flexibility; Alembic for schema evolution.
- **`init.sql` owns the schema**; Alembic owns evolution. First migration is an empty stamp.
- **`SensorHourly`** uses a separate `DeclarativeBase` (`_ViewBase`) to stay out of Alembic's metadata.
- **`sensor_readings` has no real PK** — composite `primary_key=True` on (time, device_id, property) as a mapper workaround.
- **`facts` hypertable** uses composite PK `(time, id)` as required by TimescaleDB.
- **`property`** is a Python reserved word — uses `Column("property", Text, ...)`.
- **`metadata`** column on facts — ORM attribute is `metadata_`, Pydantic schema uses `validation_alias="metadata_"`.
- **Health endpoint** returns HTTP 503 when degraded so K8s probes detect failures.
- **Fact engine** hot-reloads rules via file mtime check every cycle.

## Dependencies

fastapi, sqlalchemy[asyncio], asyncpg, alembic, pyyaml, pydantic-settings, structlog, uvicorn

## Build & Deploy

```bash
just build-deploy api
just logs api

# Create a new migration
cd api && alembic revision --autogenerate -m "description"
```

Depends on: **timescaledb**