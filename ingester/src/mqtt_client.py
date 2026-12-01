from __future__ import annotations

import asyncio
import json
import pathlib
import time
from datetime import datetime, timezone

import aiomqtt
import structlog

from . import metrics
from .config import PlugConfig, settings
from .db import ingest_reading, log_error, upsert_profile, upsert_variable
from .models import (
    MQTTProfileMessage,
    MQTTSensorMessage,
    MQTTVariableMessage,
    NormalizedReading,
    Z2M_SMOKE_MAP,
    Z2M_WEATHER_MAP,
    Z2M_SensorMap,
    normalize_mqtt,
    normalize_z2m,
    normalize_z2m_plug,
)

logger = structlog.get_logger()

HEALTH_FILE = pathlib.Path("/tmp/health")

# Zigbee2MQTT device registry: friendly_name -> (base_id, device_prefix, room_id, room_name, sensor_map)
Z2M_DEVICES: dict[str, tuple[int, str, int, str, Z2M_SensorMap]] = {
    "ws90_weather_station": (90000, "WS90", 225, "Exterior", Z2M_WEATHER_MAP),
}

# Register smoke sensor if configured
if settings.smoke_z2m_device:
    Z2M_DEVICES[settings.smoke_z2m_device] = (91000, settings.smoke_z2m_device, 220, "Bucatarie", Z2M_SMOKE_MAP)

# Zigbee2MQTT smart plugs, keyed by friendly_name. Kept separate from
# Z2M_DEVICES because a plug writes several properties onto a few real HC3
# device ids rather than one synthetic device per field.
Z2M_PLUGS: dict[str, PlugConfig] = {
    plug.friendly_name: plug for plug in settings.get_plug_configs()
}

# Last value written per (device_id, property), for the change-only filter below.
# Sentinel rather than None because None is a legitimate cached half of the pair.
_UNSEEN = object()
_plug_last_values: dict[tuple[int, str], tuple[float | None, str | None]] = {}

# Track last message time for REST fallback staleness detection
last_mqtt_message_time: datetime | None = None


def touch_health() -> None:
    HEALTH_FILE.touch()


async def handle_message(message: aiomqtt.Message) -> None:
    global last_mqtt_message_time
    payload = message.payload
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")

    topic = str(message.topic)

    # Route Zigbee2MQTT messages
    if topic.startswith("zigbee2mqtt/"):
        await _handle_z2m_message(topic, payload)
        return

    # Skip heartbeat messages
    if topic == "fibaro/status/heartbeat":
        logger.debug("heartbeat_received")
        metrics.mqtt_messages_total.labels(source="heartbeat").inc()
        touch_health()
        last_mqtt_message_time = datetime.now(timezone.utc)
        return

    if topic == "fibaro/status/connection" or topic.endswith("/status/connection"):
        logger.debug("connection_status", topic=topic)
        return

    # System-level topics (profiles, variables)
    if topic.startswith("fibaro/system/"):
        try:
            data = json.loads(payload)
            await _handle_system_message(topic, data)
            metrics.mqtt_messages_total.labels(source="system").inc()
            touch_health()
            last_mqtt_message_time = datetime.now(timezone.utc)
        except json.JSONDecodeError as exc:
            logger.error("mqtt_json_decode_error", topic=topic, error=str(exc))
            await log_error("mqtt", payload, f"JSON decode error: {exc}")
        except Exception as exc:
            logger.error("mqtt_system_processing_error", topic=topic, error=str(exc))
            await log_error("mqtt", payload, str(exc))
        return

    # Device property messages
    try:
        data = json.loads(payload)
        msg = MQTTSensorMessage(**data)
        reading = normalize_mqtt(msg)
        await ingest_reading(reading, source="mqtt")
        metrics.mqtt_messages_total.labels(source="sensor").inc()
        metrics.last_fibaro_update_timestamp_seconds.set(time.time())
        touch_health()
        last_mqtt_message_time = datetime.now(timezone.utc)
    except json.JSONDecodeError as exc:
        logger.error("mqtt_json_decode_error", topic=topic, error=str(exc))
        await log_error("mqtt", payload, f"JSON decode error: {exc}")
    except Exception as exc:
        logger.error("mqtt_processing_error", topic=topic, error=str(exc))
        await log_error("mqtt", payload, str(exc))


async def _handle_z2m_message(topic: str, payload: str) -> None:
    global last_mqtt_message_time

    # Skip bridge status/logging topics
    friendly_name = topic.removeprefix("zigbee2mqtt/")
    if friendly_name.startswith("bridge/") or "/" in friendly_name:
        return

    plug = Z2M_PLUGS.get(friendly_name)
    if plug is not None:
        await _handle_z2m_plug_message(plug, payload)
        return

    device_entry = Z2M_DEVICES.get(friendly_name)
    if device_entry is None:
        logger.debug("z2m_unknown_device", friendly_name=friendly_name)
        return

    base_id, device_prefix, room_id, room_name, sensor_map = device_entry

    try:
        data = json.loads(payload)
        readings = normalize_z2m(data, base_id, device_prefix, room_id, room_name, sensor_map)
        for reading in readings:
            await ingest_reading(reading, source="z2m")
        metrics.mqtt_messages_total.labels(source="z2m").inc()
        if friendly_name == "ws90_weather_station" and readings:
            metrics.last_weather_station_update_timestamp_seconds.set(time.time())
        if settings.smoke_z2m_device and friendly_name == settings.smoke_z2m_device and readings:
            metrics.last_smoke_sensor_update_timestamp_seconds.set(time.time())
        touch_health()
        last_mqtt_message_time = datetime.now(timezone.utc)
        logger.info("z2m_ingested", device=friendly_name, readings=len(readings))
    except json.JSONDecodeError as exc:
        logger.error("z2m_json_decode_error", topic=topic, error=str(exc))
        await log_error("z2m", payload, f"JSON decode error: {exc}")
    except Exception as exc:
        logger.error("z2m_processing_error", topic=topic, error=str(exc))
        await log_error("z2m", payload, str(exc))


def changed_readings(
    readings: list[NormalizedReading],
    cache: dict[tuple[int, str], tuple[float | None, str | None]],
) -> list[NormalizedReading]:
    """Drop readings whose value is unchanged since the last message, updating `cache`.

    Mirrors FibaroMQTTBridge's `lastValues` diff (fibaro/FibaroMQTTBridge.lua):
    HC3 publishes a plug property only when it actually changes, which is why
    the HC3-paired plugs cost ~2.4k rows/day each rather than one row per poll.
    Zigbee2MQTT reports on a timer instead, so without this filter a migrated
    plug writes every 10s whether or not anything happened.

    Unlike the Lua version, the *first* value seen for a property is written
    rather than silently recorded as a baseline. HC3 skips it to avoid a flood
    when its startup poll walks every device at once; here it is a handful of
    rows per plug per pod restart, and skipping them would leave the freshly
    restarted ingester with no record of the current state until it changes.
    """
    fresh: list[NormalizedReading] = []
    for reading in readings:
        key = (reading.device_id, reading.property)
        value = (reading.value_num, reading.value_text)
        if cache.get(key, _UNSEEN) == value:
            continue
        cache[key] = value
        fresh.append(reading)
    return fresh


async def _handle_z2m_plug_message(plug: PlugConfig, payload: str) -> None:
    global last_mqtt_message_time

    try:
        data = json.loads(payload)
        readings = normalize_z2m_plug(
            data, plug.device_ids, plug.name, plug.room_id, plug.room_name
        )
        fresh = changed_readings(readings, _plug_last_values)
        for reading in fresh:
            await ingest_reading(reading, source="z2m")
        metrics.mqtt_messages_total.labels(source="z2m").inc()
        # Deliberately set on every parsed message, not just the ones that wrote
        # a row: with change-only ingestion a plug sitting at a steady 0 W is
        # silent in the database, so this gauge is the only thing left that can
        # tell "nothing changed" apart from "the plug fell off the network".
        if readings:
            metrics.last_plug_update_timestamp_seconds.labels(plug=plug.name).set(time.time())
        touch_health()
        last_mqtt_message_time = datetime.now(timezone.utc)
        logger.debug(
            "z2m_plug_ingested",
            device=plug.friendly_name,
            readings=len(fresh),
            unchanged=len(readings) - len(fresh),
        )
    except json.JSONDecodeError as exc:
        logger.error("z2m_plug_json_decode_error", plug=plug.friendly_name, error=str(exc))
        await log_error("z2m", payload, f"JSON decode error: {exc}")
    except Exception as exc:
        logger.error("z2m_plug_processing_error", plug=plug.friendly_name, error=str(exc))
        await log_error("z2m", payload, str(exc))


async def _handle_system_message(topic: str, data: dict) -> None:
    if topic == "fibaro/system/profile":
        msg = MQTTProfileMessage(**data)
        await upsert_profile(msg)
    elif topic.startswith("fibaro/system/variables/"):
        msg = MQTTVariableMessage(**data)
        await upsert_variable(msg)
    else:
        logger.debug("unknown_system_topic", topic=topic)


async def _health_loop() -> None:
    """Periodically touch health file to satisfy liveness probe."""
    while True:
        touch_health()
        await asyncio.sleep(30)


async def run_mqtt_subscriber() -> None:
    logger.info(
        "mqtt_connecting",
        broker=settings.mqtt_broker,
        port=settings.mqtt_port,
        topics=settings.mqtt_topics,
    )
    async with aiomqtt.Client(
        hostname=settings.mqtt_broker,
        port=settings.mqtt_port,
    ) as client:
        for topic in settings.mqtt_topics:
            await client.subscribe(topic)
            logger.info("mqtt_subscribed", topic=topic)
        metrics.mqtt_connected.set(1)
        touch_health()
        health_task = asyncio.create_task(_health_loop())
        try:
            async for message in client.messages:
                await handle_message(message)
        finally:
            health_task.cancel()
