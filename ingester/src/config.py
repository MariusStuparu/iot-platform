from __future__ import annotations

import inspect
import json
import os

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings

import dataclasses

from .models import PlugRole, TadoZone


class PlugConfig:
    """A single Zigbee2MQTT smart plug parsed from the Z2M_PLUGS JSON array.

    `plug_device_id` (and the optional meter ids) are the *HC3* device ids the
    plug already used before migrating to Zigbee2MQTT — reusing them keeps
    sensor_readings history, fact rules and the appliance analyses continuous
    across the cutover. A plug with no HC3 past can take any free id.
    """

    def __init__(self, *, friendly_name: str, name: str, plug_device_id: int,
                 room_id: int | None = None, room_name: str | None = None,
                 amp_device_id: int | None = None,
                 volt_device_id: int | None = None) -> None:
        self.friendly_name = friendly_name
        self.name = name
        self.room_id = room_id
        self.room_name = room_name
        self.device_ids: dict[PlugRole, int] = {PlugRole.PLUG: plug_device_id}
        if amp_device_id is not None:
            self.device_ids[PlugRole.AMP] = amp_device_id
        if volt_device_id is not None:
            self.device_ids[PlugRole.VOLT] = volt_device_id

    def __repr__(self) -> str:
        return f"PlugConfig(friendly_name={self.friendly_name!r}, ids={self.device_ids})"


# Derived from the signature rather than hand-listed, so adding a field to
# PlugConfig can never leave the validator rejecting a valid key.
_PLUG_CONFIG_PARAMS = {
    name: param
    for name, param in inspect.signature(PlugConfig.__init__).parameters.items()
    if name != "self"
}
PLUG_CONFIG_KEYS: frozenset[str] = frozenset(_PLUG_CONFIG_PARAMS)
PLUG_CONFIG_REQUIRED_KEYS: frozenset[str] = frozenset(
    name
    for name, param in _PLUG_CONFIG_PARAMS.items()
    if param.default is inspect.Parameter.empty
)


_TADO_ZONE_FIELDS = {f.name: f for f in dataclasses.fields(TadoZone)}
TADO_ZONE_KEYS: frozenset[str] = frozenset(_TADO_ZONE_FIELDS)
TADO_ZONE_REQUIRED_KEYS: frozenset[str] = frozenset(
    name
    for name, field in _TADO_ZONE_FIELDS.items()
    if field.default is dataclasses.MISSING
)


class Settings(BaseSettings):
    # MQTT
    mqtt_broker: str = os.getenv("MQTT_BROKER", "mosquitto")
    mqtt_port: int = int(os.getenv("MQTT_PORT", 1883))
    mqtt_topics: list[str] = ["fibaro/#", "zigbee2mqtt/#"]

    # PostgreSQL
    postgres_host: str = os.getenv("POSTGRES_HOST", "localhost")
    postgres_port: int = int(os.getenv("POSTGRES_PORT", "5432"))
    postgres_user: str = os.getenv("POSTGRES_USER", "postgres")
    postgres_password: str = os.getenv("POSTGRES_PASSWORD", "")
    postgres_db: str = os.getenv("POSTGRES_DB", "iot_sensors")

    # Zigbee2MQTT smoke sensor friendly name (empty = disabled)
    smoke_z2m_device: str = os.getenv("SMOKE_Z2M_DEVICE", "")

    # Zigbee2MQTT smart plugs. JSON array:
    # [{"friendly_name": "plug_fridge", "name": "fridge", "plug_device_id": 181,
    #   "amp_device_id": 182, "volt_device_id": 183,
    #   "room_id": 220, "room_name": "Bucatarie"}, ...]
    z2m_plugs: str = Field(default="[]", validation_alias="Z2M_PLUGS")

    # tado-local base URL for the heating/window poller (empty = disabled). Reached via
    # the node IP + NodePort: the ClusterIP Service refused connections from pods.
    tado_local_url: str = os.getenv("TADO_LOCAL_URL", "")
    tado_poll_interval_seconds: int = int(os.getenv("TADO_POLL_INTERVAL_SECONDS", "60"))

    # Tado zones -> HC3 setpoint-child device ids. JSON array:
    # [{"zone_id": 1, "device_id": 215, "name": "living",
    #   "room_id": 219, "room_name": "Sufragerie"}, ...]
    tado_zones: str = Field(default="[]", validation_alias="TADO_ZONES")

    # HC3 REST (battery poller)
    hc3_host: str = os.getenv("HC3_HOST", "fibaro")
    hc3_user: str = os.getenv("HC3_USER", "hc3")
    hc3_password: str = os.getenv("HC3_PASSWORD", "")

    @field_validator("z2m_plugs", mode="before")
    @classmethod
    def _validate_plugs(cls, v: str) -> str:
        """Reject a malformed plug list at construction, not at first message.

        Z2M_PLUGS is hand-edited in a Kubernetes secret and will grow an entry
        per plug as they migrate off HC3. PlugConfig is keyword-only with no
        **kwargs, so a typo'd key would otherwise raise TypeError at import of
        mqtt_client — and a duplicated device id would silently merge two
        appliances' history into one series, which nothing downstream can undo.
        """
        entries = json.loads(v)  # raises on invalid JSON
        if not isinstance(entries, list):
            raise ValueError("Z2M_PLUGS must be a JSON array")

        seen_names: set[str] = set()
        seen_ids: set[int] = set()
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ValueError(f"Z2M_PLUGS[{index}] must be a JSON object")
            unknown = sorted(set(entry) - PLUG_CONFIG_KEYS)
            if unknown:
                raise ValueError(
                    f"Z2M_PLUGS[{index}] has unknown key(s) {', '.join(unknown)} — "
                    f"valid keys are {', '.join(sorted(PLUG_CONFIG_KEYS))}"
                )
            missing = sorted(PLUG_CONFIG_REQUIRED_KEYS - set(entry))
            if missing:
                raise ValueError(
                    f"Z2M_PLUGS[{index}] is missing required key(s) {', '.join(missing)}"
                )

            friendly_name = entry["friendly_name"]
            if friendly_name in seen_names:
                raise ValueError(
                    f"Z2M_PLUGS[{index}] repeats friendly_name {friendly_name!r} — "
                    "one Zigbee2MQTT topic cannot map to two plugs"
                )
            seen_names.add(friendly_name)

            for key in ("plug_device_id", "amp_device_id", "volt_device_id"):
                device_id = entry.get(key)
                if device_id is None:
                    continue
                if device_id in seen_ids:
                    raise ValueError(
                        f"Z2M_PLUGS[{index}].{key} reuses device id {device_id}, "
                        "which would merge two devices' readings into one series"
                    )
                seen_ids.add(device_id)

        return v

    @field_validator("tado_zones", mode="before")
    @classmethod
    def _validate_tado_zones(cls, v: str) -> str:
        """Same eager checks as Z2M_PLUGS: a duplicated device id would interleave two
        rooms' heating history into one series."""
        entries = json.loads(v)
        if not isinstance(entries, list):
            raise ValueError("TADO_ZONES must be a JSON array")

        seen_zones: set[int] = set()
        seen_ids: set[int] = set()
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise ValueError(f"TADO_ZONES[{index}] must be a JSON object")
            unknown = sorted(set(entry) - TADO_ZONE_KEYS)
            if unknown:
                raise ValueError(
                    f"TADO_ZONES[{index}] has unknown key(s) {', '.join(unknown)} — "
                    f"valid keys are {', '.join(sorted(TADO_ZONE_KEYS))}"
                )
            missing = sorted(TADO_ZONE_REQUIRED_KEYS - set(entry))
            if missing:
                raise ValueError(
                    f"TADO_ZONES[{index}] is missing required key(s) {', '.join(missing)}"
                )
            if entry["zone_id"] in seen_zones:
                raise ValueError(f"TADO_ZONES[{index}] repeats zone_id {entry['zone_id']}")
            seen_zones.add(entry["zone_id"])
            if entry["device_id"] in seen_ids:
                raise ValueError(
                    f"TADO_ZONES[{index}] reuses device id {entry['device_id']}, "
                    "which would merge two zones' readings into one series"
                )
            seen_ids.add(entry["device_id"])

        return v

    def get_tado_zones(self) -> list[TadoZone]:
        return [TadoZone(**entry) for entry in json.loads(self.tado_zones)]

    def get_plug_configs(self) -> list[PlugConfig]:
        raw = json.loads(self.z2m_plugs)
        return [PlugConfig(**entry) for entry in raw]

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


settings = Settings()
