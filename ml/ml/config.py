import os

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}

    # PostgreSQL (port-forward: kubectl -n iot port-forward svc/timescaledb 5432:5432)
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = os.getenv("POSTGRES_USER", "iot_admin")
    postgres_password: str = os.getenv("POSTGRES_PASSWORD", "")
    postgres_db: str = os.getenv("POSTGRES_DB", "iot_sensors")

    # Cold storage (Garage lives on the NAS cluster — reach it over the LAN at
    # 192.168.0.150:61900, or port-forward with --context default)
    storage_endpoint: str = "192.168.0.150:61900"
    storage_access_key: str = os.getenv("STORAGE_ACCESS_KEY", "")
    storage_secret_key: str = os.getenv("STORAGE_SECRET_KEY", "")
    storage_bucket: str = os.getenv("STORAGE_BUCKET", "iot-cold-storage")
    storage_secure: bool = False
    # Garage signs SigV4 against s3_region = "garage"; an unset region defaults the
    # SDK to "us-east-1" and every request fails with AuthorizationHeaderMalformed.
    storage_region: str = os.getenv("STORAGE_REGION", "garage")

    # Training
    training_days: int = 90
    min_rows_per_device: int = 24

    # Plug energy models (energy.py, forecast.py). History older than the live
    # plug_energy_hourly aggregate is rebuilt from the Garage Parquet archive.
    energy_history_days: int = 180
    energy_tz: str = "Europe/Bucharest"  # local days/months, same as the mailer's MAIL_TZ
    forecast_backtest_days: int = 35

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


settings = Settings()
