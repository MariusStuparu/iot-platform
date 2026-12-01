from __future__ import annotations

import time
from datetime import datetime, timezone

import httpx
import structlog

from . import metrics
from .config import settings
from .db import get_device_rooms, ingest_reading, log_error
from .models import NormalizedReading, device_type_from_name

logger = structlog.get_logger()


class BatteryPoller:
    """Polls HC3 REST API for battery levels and dead status."""

    async def poll(self) -> None:
        logger.info("battery_poll_start")
        _start = time.monotonic()

        try:
            async with httpx.AsyncClient(
                base_url=f"http://{settings.hc3_host}",
                auth=(settings.hc3_user, settings.hc3_password),
                timeout=30.0,
            ) as client:
                resp = await client.get("/api/devices")
                resp.raise_for_status()
                devices = resp.json()

            device_rooms = await get_device_rooms()

            count = 0
            now = datetime.now(timezone.utc)

            for device in devices:
                device_id = device.get("id")
                properties = device.get("properties", {})
                battery_level = properties.get("batteryLevel")

                if battery_level is None:
                    continue

                room_id, room_name = device_rooms.get(device_id, (None, None))

                device_name = device.get("name", "Unknown")
                device_type = device_type_from_name(device_name)

                for prop_name, unit in (("batteryLevel", "%"), ("dead", None)):
                    prop_value = properties.get(prop_name)
                    if prop_value is None:
                        continue

                    value_num = None
                    value_text = None
                    if isinstance(prop_value, (int, float)) and not isinstance(prop_value, bool):
                        value_num = float(prop_value)
                    else:
                        value_text = str(prop_value)

                    reading = NormalizedReading(
                        device_id=device_id,
                        device_name=device_name,
                        device_type=device_type,
                        room_id=room_id,
                        room_name=room_name,
                        property=prop_name,
                        value_num=value_num,
                        value_text=value_text,
                        unit=unit,
                        time=now,
                    )
                    await ingest_reading(reading, source="rest")
                    count += 1

            metrics.battery_poll_duration_seconds.observe(time.monotonic() - _start)
            metrics.battery_polls_total.inc()
            logger.info("battery_poll_complete", readings_ingested=count)

        except Exception as exc:
            logger.error("battery_poll_error", error=str(exc))
            await log_error("rest", None, str(exc))