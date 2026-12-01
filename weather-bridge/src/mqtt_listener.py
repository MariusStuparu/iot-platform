from __future__ import annotations

import json
from datetime import datetime, timezone

import aiomqtt
import structlog

from .config import settings

logger = structlog.get_logger()

# Cached latest weather data
_latest: dict | None = None
_updated_at: datetime | None = None

# MQTT connection state
_mqtt_connected: bool = False

# Fields excluded from the cached weather payload (Z2M metadata, not sensor data)
_WEATHER_EXCLUDE = frozenset({"linkquality", "last_seen"})


def get_latest() -> tuple[dict | None, datetime | None]:
    return _latest, _updated_at


def is_mqtt_connected() -> bool:
    return _mqtt_connected


async def run_mqtt_listener() -> None:
    global _latest, _updated_at, _mqtt_connected

    logger.info(
        "mqtt_connecting",
        broker=settings.mqtt_broker,
        port=settings.mqtt_port,
        topic=settings.z2m_topic,
    )
    try:
        async with aiomqtt.Client(
            hostname=settings.mqtt_broker,
            port=settings.mqtt_port,
        ) as client:
            await client.subscribe(settings.z2m_topic)
            logger.info("mqtt_subscribed", topic=settings.z2m_topic)
            _mqtt_connected = True

            async for message in client.messages:
                try:
                    payload = message.payload
                    if isinstance(payload, bytes):
                        payload = payload.decode("utf-8")
                    data = json.loads(payload)
                    topic = str(message.topic)

                    if topic == settings.z2m_topic:
                        _latest = {k: v for k, v in data.items() if k not in _WEATHER_EXCLUDE}
                        rain_status = _latest.get("rain_status", False)
                        rain_rate = _latest.get("rain_rate") or 0.0
                        if not rain_status:
                            _latest["rain_intensity"] = 0
                        elif rain_rate < 2.5:
                            _latest["rain_intensity"] = 1
                        elif rain_rate < 7.6:
                            _latest["rain_intensity"] = 2
                        else:
                            _latest["rain_intensity"] = 3
                        _updated_at = datetime.now(timezone.utc)
                        logger.debug("weather_updated", fields=len(_latest))
                except Exception as exc:
                    logger.error("mqtt_parse_error", error=str(exc))
    finally:
        _mqtt_connected = False
        logger.info("mqtt_disconnected")
