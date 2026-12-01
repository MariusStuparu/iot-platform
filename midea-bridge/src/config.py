from __future__ import annotations

import inspect
import json

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# devices.device_type vocabulary is a short uppercase code. QuickApp parents are
# MISC — see device 99 "Tado® Thermostat", the same shape in the same room.
HC3_DEVICE_TYPE = "MISC"


class DeviceConfig:
    """Single Midea device configuration parsed from MIDEA_DEVICES JSON."""

    def __init__(self, *, id: int, ip: str, port: int = 6444, token: str = "",
                 key: str = "", hc3_device_id: int | None = None,
                 hc3_device_name: str = "Midea A/C", hc3_room_id: int | None = None,
                 hc3_room_name: str | None = None) -> None:
        self.id = id
        self.ip = ip
        self.port = port
        self.token = token
        self.key = key
        # The Midea LAN id overflows Postgres integer and is absent from the
        # devices table, so facts anchor to the HC3 QuickApp parent instead.
        # Without a mapping, facts are still written with device_id NULL.
        self.hc3_device_id = hc3_device_id
        self.hc3_device_name = hc3_device_name
        self.hc3_room_id = hc3_room_id
        self.hc3_room_name = hc3_room_name

    def __repr__(self) -> str:
        return f"DeviceConfig(id={self.id}, ip={self.ip})"


# Derived from the signature rather than hand-listed, so adding a field to
# DeviceConfig can never leave the validator rejecting a valid key.
_DEVICE_CONFIG_PARAMS = {
    name: param
    for name, param in inspect.signature(DeviceConfig.__init__).parameters.items()
    if name != "self"
}
DEVICE_CONFIG_KEYS: frozenset[str] = frozenset(_DEVICE_CONFIG_PARAMS)
DEVICE_CONFIG_REQUIRED_KEYS: frozenset[str] = frozenset(
    name
    for name, param in _DEVICE_CONFIG_PARAMS.items()
    if param.default is inspect.Parameter.empty
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False)

    # JSON array: [{"id": 123, "ip": "192.168.x.x", "token": "...", "key": "..."}, ...]
    midea_devices: str = Field(default="[]", validation_alias="MIDEA_DEVICES")
    midea_poll_interval: int = Field(default=30, validation_alias="MIDEA_POLL_INTERVAL")
    host: str = Field(default="0.0.0.0", validation_alias="HOST")
    port: int = Field(default=8001, validation_alias="PORT")
    postgres_host: str = Field(default="timescaledb", validation_alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5432, validation_alias="POSTGRES_PORT")
    postgres_user: str = Field(default="postgres", validation_alias="POSTGRES_USER")
    postgres_password: str = Field(default="", validation_alias="POSTGRES_PASSWORD")
    postgres_db: str = Field(default="iot_sensors", validation_alias="POSTGRES_DB")

    @field_validator("midea_devices", mode="before")
    @classmethod
    def _validate_json(cls, v: str) -> str:
        """Reject a malformed device list at construction, not at first use.

        MIDEA_DEVICES is hand-edited in a Kubernetes secret. DeviceConfig is
        keyword-only with no **kwargs, so a typo'd key raises TypeError deep
        inside the startup task — where it used to kill the poll loop while
        /health stayed green. Validating here fails the process at import with a
        message that names the offending key.
        """
        entries = json.loads(v)  # raises on invalid JSON
        if not isinstance(entries, list):
            raise ValueError("MIDEA_DEVICES must be a JSON array")
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ValueError(f"MIDEA_DEVICES[{index}] must be a JSON object")
            unknown = sorted(set(entry) - DEVICE_CONFIG_KEYS)
            if unknown:
                raise ValueError(
                    f"MIDEA_DEVICES[{index}] has unknown key(s) {', '.join(unknown)} — "
                    f"valid keys are {', '.join(sorted(DEVICE_CONFIG_KEYS))}"
                )
            missing = sorted(DEVICE_CONFIG_REQUIRED_KEYS - set(entry))
            if missing:
                raise ValueError(
                    f"MIDEA_DEVICES[{index}] is missing required key(s) {', '.join(missing)}"
                )
        return v

    def get_device_configs(self) -> list[DeviceConfig]:
        raw = json.loads(self.midea_devices)
        return [DeviceConfig(**entry) for entry in raw]

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


settings = Settings()
