from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from pydantic import BaseModel, field_validator
from enum import Enum


class MQTTSensorMessage(BaseModel):
    """Raw payload from Fibaro MQTT QuickApp."""
    deviceId: int
    deviceName: str
    deviceType: str
    property: str
    value: float | str | bool | None
    unit: str | None = None
    timestamp: str
    roomId: int | None = None
    roomName: str | None = None


class NormalizedReading(BaseModel):
    """Common format for both MQTT and REST-sourced readings."""
    device_id: int
    device_name: str
    device_type: DeviceType
    room_id: int | None
    room_name: str | None
    property: str
    value_num: float | None
    value_text: str | None
    unit: str | None
    time: datetime

    @field_validator("time", mode="before")
    @classmethod
    def parse_time(cls, v: str | datetime) -> datetime:
        if isinstance(v, str):
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        return v


class DeviceType(str, Enum):
    MISC   = "MISC"
    MOTION = "MOTION"
    TEMP   = "TEMP"
    LUX    = "LUX"
    HUE    = "HUE"
    DOOR   = "DOOR"
    HUMID  = "HUMID"
    PLUG   = "PLUG"
    FLOOD  = "FLOOD"
    SMOKE  = "SMOKE"
    SOUND  = "SOUND"
    BARO    = "BARO"
    WEATHER = "WEATHER"
    AMP     = "AMP"
    VOLT    = "VOLT"
    THERMO  = "THERMO"
    WINDOW  = "WINDOW"

    @classmethod
    def _missing_(cls, value: object) -> DeviceType:
        # Signature must match Enum._missing_(cls, value: object) — the name and
        # the widened type are both load-bearing for the override check. Any
        # unrecognised device type falls back to MISC.
        return DeviceType.MISC

def device_type_from_name(device_name: str) -> DeviceType:
    """The platform's device type is the first word of the HC3 name ("DOOR main" → DOOR).

    Every writer of `devices.device_type` must use this. HC3's own type string
    ("com.fibaro.doorSensor") is not a DeviceType, so passing it falls back to MISC — the
    daily battery poller did exactly that, flipping every battery device to MISC each
    afternoon until its next MQTT message flipped it back, and dropping it from every
    query that filters on device_type in between.
    """
    return DeviceType(device_name.split(" ")[0])


class MQTTProfileMessage(BaseModel):
    """Payload from fibaro/system/profile topic."""
    profileId: int
    profileName: str
    timestamp: str


class MQTTVariableMessage(BaseModel):
    """Payload from fibaro/system/variables/{name} topic."""
    name: str
    value: str
    readOnly: bool = False
    timestamp: str


# Per-device Zigbee2MQTT sensor maps: z2m_field -> (id_offset, name_suffix, property, unit, device_type)
Z2M_SensorMap = dict[str, tuple[int, str, str, str, DeviceType]]

Z2M_WEATHER_MAP: Z2M_SensorMap = {
    "temperature":          (1,  "Temperature",    "value", "°C",    DeviceType.TEMP),
    "humidity":             (2,  "Humidity",        "value", "%",     DeviceType.HUMID),
    "illuminance":          (3,  "Luminosity",     "value", "lux",   DeviceType.LUX),
    "pressure":             (4,  "Pressure",       "value", "kPa",  DeviceType.BARO),
    "wind_speed":           (5,  "Wind Speed",     "value", "m/s",   DeviceType.WEATHER),
    "wind_direction":       (6,  "Wind Direction", "value", "°",     DeviceType.WEATHER),
    "uv_index":             (7,  "UV Index",       "value", "UV",    DeviceType.WEATHER),
    "battery":              (8,  "Battery",        "value", "%",     DeviceType.WEATHER),
    "gust_speed":           (9,  "Gust Speed",     "value", "m/s",   DeviceType.WEATHER),
    "precipitation":        (10, "Precipitation",  "value", "mm",    DeviceType.WEATHER),
    "dew_point":            (11, "Dew Point",      "value", "°C",    DeviceType.TEMP),
    "wind_chill":           (12, "Wind Chill",     "value", "°C",    DeviceType.TEMP),
    "humidex":              (13, "Humidex",        "value", "°C",    DeviceType.TEMP),
    "apparent_temperature": (14, "Apparent Temp",  "value", "°C",    DeviceType.TEMP),
    "heat_stress":          (15, "Heat Stress",    "value", "%",     DeviceType.WEATHER),
    "rain_rate":            (16, "Rain Rate",      "value", "mm/h",  DeviceType.WEATHER),
    "pressure_trend":       (17, "Pressure Trend", "value", "kPa/h",  DeviceType.BARO),
    "rain_status":          (18, "Rain Status",    "value", "",       DeviceType.WEATHER),
}

# Battery-only: the smoke sensor's alarm/tamper state is not tracked here,
# just its battery level (see CLAUDE.md's smoke sensor note).
Z2M_SMOKE_MAP: Z2M_SensorMap = {
    "battery": (2, "Battery", "value", "%", DeviceType.SMOKE),
}


def normalize_z2m(
    payload: dict,
    base_id: int,
    device_prefix: str,
    room_id: int | None,
    room_name: str,
    sensor_map: Z2M_SensorMap = Z2M_WEATHER_MAP,
) -> list[NormalizedReading]:
    """Split a Zigbee2MQTT payload into one NormalizedReading per sensor field."""
    readings: list[NormalizedReading] = []
    now = datetime.now(timezone.utc)

    for field, (offset, suffix, prop, unit, dtype) in sensor_map.items():
        value = payload.get(field)
        if value is None:
            continue

        value_num = None
        value_text = None
        if isinstance(value, bool):
            value_text = str(value).lower()
        elif isinstance(value, (int, float)):
            value_num = float(value)
        else:
            value_text = str(value)

        device_name = f"{dtype.value} {device_prefix} {suffix}"
        readings.append(NormalizedReading(
            device_id=base_id + offset,
            device_name=device_name,
            device_type=dtype,
            room_id=room_id,
            room_name=room_name,
            property=prop,
            value_num=value_num,
            value_text=value_text,
            unit=unit,
            time=now,
        ))

    return readings


def normalize_mqtt(msg: MQTTSensorMessage) -> NormalizedReading:
    value_num = None
    value_text = None
    if isinstance(msg.value, bool):
        value_text = str(msg.value).lower()
    elif isinstance(msg.value, (int, float)):
        value_num = float(msg.value)
    elif msg.value is not None:
        value_text = str(msg.value)

    return NormalizedReading(
        device_id=msg.deviceId,
        device_name=msg.deviceName,
        device_type=device_type_from_name(msg.deviceName),
        room_id=msg.roomId,
        room_name=msg.roomName,
        property=msg.property,
        value_num=value_num,
        value_text=value_text,
        unit=msg.unit,
        time=datetime.fromisoformat(msg.timestamp.replace("Z", "+00:00"))
    )


class PlugRole(str, Enum):
    """Which of a plug's three HC3-side devices a Z2M field belongs to.

    An HC3-paired Sonoff plug is not one device but three — the plug itself
    plus an "AMP meter" and a "VOLT meter" child on adjacent device ids (181 /
    182 / 183 for the fridge, 193 / 194 / 195 for the washing machine, ...).
    Migrating a plug to Zigbee2MQTT keeps that split so existing history,
    rules and analyses continue to resolve against the same device ids.
    """
    PLUG = "plug"
    AMP  = "amp"
    VOLT = "volt"


# role -> (device_type, device_name template). The templates reproduce the names
# the HC3 bridge already registered, so a migrated plug upserts its own row
# rather than renaming it.
PLUG_ROLE_DEVICES: dict[PlugRole, tuple[DeviceType, str]] = {
    PlugRole.PLUG: (DeviceType.PLUG, "PLUG {name}"),
    PlugRole.AMP:  (DeviceType.AMP,  "AMP meter {name}"),
    PlugRole.VOLT: (DeviceType.VOLT, "VOLT meter {name}"),
}

# Zigbee2MQTT smart-plug field map: z2m_field -> (role, property, unit).
# Property names and units mirror what the HC3 bridge published for the same
# hardware: power/energy on the plug, a bare "value" on each meter child.
Z2M_PLUG_MAP: dict[str, tuple[PlugRole, str, str | None]] = {
    "power":   (PlugRole.PLUG, "power",  "W"),
    "energy":  (PlugRole.PLUG, "energy", "kWh"),
    "state":   (PlugRole.PLUG, "state",  None),
    "current": (PlugRole.AMP,  "value",  "A"),
    "voltage": (PlugRole.VOLT, "value",  "V"),
}


def normalize_z2m_plug(
    payload: dict,
    device_ids: dict[PlugRole, int],
    name: str,
    room_id: int | None,
    room_name: str | None,
) -> list[NormalizedReading]:
    """Split a Zigbee2MQTT smart-plug payload into readings across its devices.

    Unlike normalize_z2m(), which fans one payload out to a synthetic device per
    field, a plug writes several properties onto a small fixed set of real
    device ids. Roles absent from `device_ids` (a plug with no meter children,
    e.g. the older FGWP102) are skipped rather than invented.
    """
    readings: list[NormalizedReading] = []
    now = datetime.now(timezone.utc)

    for field, (role, prop, unit) in Z2M_PLUG_MAP.items():
        value = payload.get(field)
        if value is None:
            continue

        device_id = device_ids.get(role)
        if device_id is None:
            continue

        value_num = None
        value_text = None
        if isinstance(value, bool):
            value_text = str(value).lower()
        elif isinstance(value, (int, float)):
            value_num = float(value)
        else:
            # Z2M reports the relay as "ON"/"OFF"; store it lowercased so it
            # reads the same way as every other text-valued property.
            value_text = str(value).lower()

        device_type, name_template = PLUG_ROLE_DEVICES[role]
        readings.append(NormalizedReading(
            device_id=device_id,
            device_name=name_template.format(name=name),
            device_type=device_type,
            room_id=room_id,
            room_name=room_name,
            property=prop,
            value_num=value_num,
            value_text=value_text,
            unit=unit,
            time=now,
        ))

    return readings


@dataclass(frozen=True, slots=True)
class TadoZone:
    """One Tado zone from the TADO_ZONES JSON array, mapped onto an HC3 device id.

    `device_id` is the zone's existing HC3 "THERMO <name> setpoint" child, so the
    heating/window series lands on the same device the room already knows about —
    the same id-reuse idea as Z2M_PLUGS.
    """
    zone_id: int
    device_id: int
    name: str
    room_id: int | None = None
    room_name: str | None = None


# tado-local `GET /zones` state field -> (property, unit). HC3's Tado QuickApp writes
# heating state onto com.fibaro.temperatureSensor children, which have no such
# property, so none of this reached the database before the direct poll.
TADO_STATE_MAP: dict[str, tuple[str, str | None]] = {
    "cur_heating":   ("heating", None),
    "target_temp_c": ("target_temp", "°C"),
    "mode":          ("mode", None),
    "window_open":   ("window_open", None),
}


def normalize_tado_zones(payload: dict, zones: list[TadoZone]) -> list[NormalizedReading]:
    """Turn a tado-local `/zones` response into readings for the configured zones.

    Unmapped zones and absent fields are skipped. `window_open` is stored as
    "true"/"false" text, the same encoding the door sensors use, so an opening
    reads the same whichever sensor saw it.
    """
    by_zone = {z.zone_id: z for z in zones}
    readings: list[NormalizedReading] = []
    now = datetime.now(timezone.utc)

    for entry in payload.get("zones", []):
        zone = by_zone.get(entry.get("zone_id"))
        state = entry.get("state") or {}
        if zone is None:
            continue
        for field, (prop, unit) in TADO_STATE_MAP.items():
            value = state.get(field)
            if value is None:
                continue
            value_num = None
            value_text = None
            if isinstance(value, bool):
                value_text = str(value).lower()
            elif isinstance(value, (int, float)):
                value_num = float(value)
            else:
                value_text = str(value)
            readings.append(NormalizedReading(
                device_id=zone.device_id,
                device_name=f"THERMO {zone.name} setpoint",
                device_type=DeviceType.THERMO,
                room_id=zone.room_id,
                room_name=zone.room_name,
                property=prop,
                value_num=value_num,
                value_text=value_text,
                unit=unit,
                time=now,
            ))

    return readings
