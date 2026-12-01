import os

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # PostgreSQL
    postgres_host: str = os.getenv("POSTGRES_HOST", "localhost")
    postgres_port: int = int(os.getenv("POSTGRES_PORT", "5432"))
    postgres_user: str = os.getenv("POSTGRES_USER", "postgres")
    postgres_password: str = os.getenv("POSTGRES_PASSWORD", "")
    postgres_db: str = os.getenv("POSTGRES_DB", "iot_sensors")

    # SMTP — the same credentials Grafana sends alerts with (k8s/monitoring-secrets.yaml,
    # namespace `monitoring`), copied into `iot-secrets` because a Secret cannot be read
    # across namespaces. SMTP_HOST is reused verbatim and carries "host:port" in one value,
    # which is how Grafana's grafana.ini consumes it — see smtp_hostname/smtp_resolved_port.
    smtp_host: str = os.getenv("SMTP_HOST", "localhost:465")
    smtp_port: int = int(os.getenv("SMTP_PORT", "465"))
    smtp_user: str = os.getenv("SMTP_USER", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    smtp_from: str = os.getenv("SMTP_FROM", "")
    # implicit | starttls | none. Grafana pairs this host with startTLS_policy: NoStartTLS
    # on port 465, which is the signature of implicit TLS (SMTPS). That is an inference,
    # not proof — flip to "starttls" with SMTP_PORT=587 if the handshake fails.
    smtp_tls_mode: str = os.getenv("SMTP_TLS_MODE", "implicit")
    smtp_timeout_seconds: int = int(os.getenv("SMTP_TIMEOUT_SECONDS", "30"))

    # Recipients
    mail_to: str = os.getenv("MAIL_TO", "")

    # Schedule: local wall-clock times in report_timezone (MAIL_TZ), so the send hour
    # survives DST. These were UTC (MAIL_*_HOUR_UTC) until 2026-11-03, which moved the
    # email an hour earlier every winter.
    daily_hour: int = int(os.getenv("MAIL_DAILY_HOUR", "10"))
    daily_minute: int = int(os.getenv("MAIL_DAILY_MINUTE", "0"))
    monthly_hour: int = int(os.getenv("MAIL_MONTHLY_HOUR", "10"))
    monthly_minute: int = int(os.getenv("MAIL_MONTHLY_MINUTE", "30"))
    monthly_day: int = int(os.getenv("MAIL_MONTHLY_DAY", "1"))
    report_timezone: str = os.getenv("MAIL_TZ", "Europe/Bucharest")
    # A report more than this many hours overdue is never sent. Bounds the startup
    # catch-up: a first deploy mid-month must not fire last month's energy report,
    # and a pod down for a week must not send a week-old daily.
    max_catchup_hours: int = int(os.getenv("MAIL_MAX_CATCHUP_HOURS", "12"))

    # Content
    dry_run: bool = bool(int(os.getenv("MAIL_DRY_RUN", "0")))
    subject_prefix: str = os.getenv("MAIL_SUBJECT_PREFIX", "[Home]")
    anomaly_limit: int = int(os.getenv("MAIL_ANOMALY_LIMIT", "15"))
    chart_enabled: bool = bool(int(os.getenv("MAIL_CHART_ENABLED", "1")))
    # Escape hatch only. plug_power_hourly already filters device_type = 'PLUG', so the
    # AMP/VOLT meter children on adjacent ids never appear; leave unset.
    plug_device_ids: str = os.getenv("MAIL_PLUG_DEVICE_IDS", "")

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def smtp_hostname(self) -> str:
        return self.smtp_host.rsplit(":", 1)[0] if ":" in self.smtp_host else self.smtp_host

    @property
    def smtp_resolved_port(self) -> int:
        """Port embedded in SMTP_HOST wins over SMTP_PORT — Grafana's value carries both."""
        if ":" in self.smtp_host:
            tail = self.smtp_host.rsplit(":", 1)[1]
            if tail.isdigit():
                return int(tail)
        return self.smtp_port

    @property
    def mail_recipients(self) -> list[str]:
        return [part.strip() for part in self.mail_to.split(",") if part.strip()]

    @property
    def plug_ids(self) -> list[int]:
        return [int(p.strip()) for p in self.plug_device_ids.split(",") if p.strip()]


settings = Settings()
