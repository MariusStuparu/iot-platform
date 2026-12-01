from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Reads each field from the matching upper-case env var.

    pydantic-settings does the env lookup itself, so the values below are only
    local-dev fallbacks — k8s supplies the real ones from `iot-secrets`. Don't
    reintroduce `os.getenv(...)` defaults here: they read the same variable a
    second time, and an unset one returned None into a `str` field (or a str
    into `mqtt_port: int`), which made the annotations lies that only pydantic's
    coercion papered over.
    """

    # No default — a DSN carries credentials and has no sane fallback, so an
    # unset DATABASE_URL should fail at startup rather than at first query.
    database_url: str
    mqtt_broker: str = "mosquitto"
    mqtt_port: int = 1883
    fact_engine_interval: int = 30
    rules_file: str = "/app/rules.yml"
    # Comma-separated allowed CORS origins. Defaults to Vite dev server ports.
    cors_origins: str = "http://localhost:5173,http://localhost:4173"


# pyright sees the field-based __init__ pydantic synthesizes and counts
# `database_url` as a missing argument; pydantic-settings supplies it from the
# environment at runtime. Keeping the field required is the point — a missing
# DATABASE_URL should raise here, at import, naming the field.
settings = Settings()  # pyright: ignore[reportCallIssue]
