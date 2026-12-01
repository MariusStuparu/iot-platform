import os

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # PostgreSQL
    postgres_host: str = os.getenv("POSTGRES_HOST", "localhost")
    postgres_port: int = int(os.getenv("POSTGRES_PORT", "5432"))
    postgres_user: str = os.getenv("POSTGRES_USER", "postgres")
    postgres_password: str = os.getenv("POSTGRES_PASSWORD", "")
    postgres_db: str = os.getenv("POSTGRES_DB", "iot_sensors")

    # LLM
    model_path: str = os.getenv("MODEL_PATH", "/models/qwen3-4b-instruct-2507-Q4_K_M.gguf")
    # Largest observed prompt is ~2.4k tokens (2780 on Phi's tokenizer, ~14%
    # denser on Qwen's) plus model_max_tokens of output. 3584 keeps ~25%
    # margin; the model trains to 262k, so this is purely a KV-cache budget.
    model_context_size: int = 3584
    # Must leave headroom under the pod's CPU limit (3500m) for the asyncio
    # loop and metrics server. With more threads than the quota can sustain,
    # llama.cpp's spin-wait barriers stall every thread when it runs dry
    # mid-layer.
    model_threads: int = 3
    model_max_tokens: int = 256

    # Schedule
    digest_hour_utc: int = 4  # Daily digest at 04:00 UTC
    thermal_hour_utc: int = 5
    battery_hour_utc: int = 6
    anomaly_interval_minutes: int = 360  # Anomaly check every 30 min
    anomaly_minute_offset: int = 15  # run anomaly at :offset and :offset+30

    # Claude A/B provider
    claude_enabled: bool = bool(int(os.getenv("CLAUDE_ENABLED", "0")))
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    claude_model: str = os.getenv("CLAUDE_MODEL", "claude-haiku-4-5")
    claude_daily_request_cap: int = int(os.getenv("CLAUDE_DAILY_REQUEST_CAP", "50"))
    claude_rpm: int = int(os.getenv("CLAUDE_RPM", "5"))
    claude_itpm: int = int(os.getenv("CLAUDE_ITPM", "10000"))
    claude_otpm: int = int(os.getenv("CLAUDE_OTPM", "4000"))
    claude_queue_maxsize: int = int(os.getenv("CLAUDE_QUEUE_MAXSIZE", "64"))

    # Knowledge base
    knowledge_files: list[str] = [
        "/app/llm-analyst/knowledge/devices.json",
        "/app/llm-analyst/knowledge/rooms.json"
    ]

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


settings = Settings()
