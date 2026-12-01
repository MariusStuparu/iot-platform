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
    storage_endpoint: str = os.getenv("STORAGE_ENDPOINT", "")
    storage_access_key: str = os.getenv("STORAGE_ACCESS_KEY", "")
    storage_secret_key: str = os.getenv("STORAGE_SECRET_KEY", "")
    storage_bucket: str = os.getenv("STORAGE_BUCKET", "")
    storage_secure: bool = False
    # Cold storage is Garage, whose default s3_region is "garage" (see k8s/garage.yaml).
    # SigV4 binds the region into the credential scope, so an unset region makes the
    # SDK sign with "us-east-1" and Garage rejects it as AuthorizationHeaderMalformed.
    storage_region: str = os.getenv("STORAGE_REGION", "garage")

    # Archive settings
    archive_after_days: int = 25
    archive_schedule_hour: int = 1  # UTC hour for daily run

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


settings = Settings()
