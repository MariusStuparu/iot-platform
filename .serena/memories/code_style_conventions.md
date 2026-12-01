# Code Style & Conventions

## Python General
- **Python 3.14**, async throughout, no blocking I/O
- **Type hints** on all function signatures
- **Relative imports** within packages: `from .config import settings`
- **structlog** for structured logging with contextual fields
- **pydantic-settings** for config (module-level `settings = Settings()` singleton)
- **Constants** in UPPERCASE: `SUPPORTED_TYPES` (Lua), `Z2M_WEATHER_MAP`, `Z2M_SMOKE_MAP`
- **Private helpers** prefixed with `_`: `_load_rules`, `_check_tcp`
- **Bool before int** in isinstance checks (bool is subclass of int in Python)

## Config Naming
- **Name config after the *role*, not the vendor.** Cold-storage vars are `STORAGE_*` /
  `storage_*`, never `MINIO_*` / `GARAGE_*` — a backend swap should be a value change, not a
  repo-wide rename. (`GARAGE_RPC_SECRET` / `GARAGE_METRICS_TOKEN` are the exception: those are
  consumed by the Garage server itself, not by our code.)
- **pydantic-settings binds field → env var automatically**, case-insensitively: field
  `storage_endpoint` reads `STORAGE_ENDPOINT` with no `os.getenv` call. The explicit
  `os.getenv(...)` defaults in the config modules are redundant for binding — renaming the
  *field* is what renames the env var.
- Secret key and container env name should be **identical** where possible, so `secretKeyRef`
  mappings are 1:1 and greppable.

## Database & SQL
- **Parameterized queries** everywhere — no string interpolation in SQL
- **Column name aliases** for Python reserved words: `Column("property", Text, ...)`
- **No shared library** between services — duplicated models intentional
- **Ingester uses raw asyncpg** (write-only, lightweight)
- **API uses SQLAlchemy 2.0 async** (query flexibility)
- **Archiver uses raw asyncpg** (like ingester)
- **init.sql owns schema**; Alembic owns evolution
- **Composite PKs**: `sensor_readings` uses (time, device_id, property), `facts` uses (time, id)
- **`property`** is reserved word — always use `Column("property", Text, ...)`
- **`metadata`** on facts — ORM attr is `metadata_`, Pydantic uses `validation_alias="metadata_"`

## Logging
- Use structlog with contextual fields: `logger.info("event_name", field1=value1, field2=value2)`
- Always include meaningful event names in log calls

## Health Checks
- Health endpoints return HTTP 503 when degraded (liveness/readiness detection)
- Check both DB and MQTT connectivity
