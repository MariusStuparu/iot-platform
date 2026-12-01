import os

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # PostgreSQL
    postgres_host: str = os.getenv("POSTGRES_HOST", "localhost")
    postgres_port: int = int(os.getenv("POSTGRES_PORT", "5432"))
    postgres_user: str = os.getenv("POSTGRES_USER", "postgres")
    postgres_password: str = os.getenv("POSTGRES_PASSWORD", "")
    postgres_db: str = os.getenv("POSTGRES_DB", "iot_sensors")

    # Cold storage (S3-compatible; currently Garage)
    storage_endpoint: str = os.getenv("STORAGE_ENDPOINT", "garage:3900")
    storage_access_key: str = os.getenv("STORAGE_ACCESS_KEY", "")
    storage_secret_key: str = os.getenv("STORAGE_SECRET_KEY", "")
    storage_bucket: str = os.getenv("STORAGE_BUCKET", "iot-cold-storage")
    storage_secure: bool = False
    # Garage signs SigV4 against s3_region = "garage"; an unset region defaults the
    # SDK to "us-east-1" and every request fails with AuthorizationHeaderMalformed.
    storage_region: str = os.getenv("STORAGE_REGION", "garage")

    # Inference
    inference_interval_minutes: int = 30
    models_prefix: str = "ml-models/anomaly/latest/model.joblib"
    anomaly_threshold: float = 0.1
    # Daily energy forecast: first inference cycle at/after this hour, in the tz the
    # model bundle was trained with (energy_forecast["tz"], Europe/Bucharest).
    forecast_local_hour: int = 1
    # Daily battery replacement forecast: first inference cycle at/after this UTC hour.
    battery_forecast_hour_utc: int = 5
    # Daily per-room thermal assessment (ml_thermal_room): first cycle at/after this UTC
    # hour *and* after the local night window has closed; before llm-analyst's 05:00 run.
    thermal_hour_utc: int = 4
    thermal_tz: str = "Europe/Bucharest"
    thermal_outdoor_device_id: int = 90001  # TEMP WS90 Temperature
    # Not room temperature: TEMP midea (110) is the A/C's intake sensor.
    thermal_exclude_device_ids: list[int] = [110]

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


settings = Settings()
