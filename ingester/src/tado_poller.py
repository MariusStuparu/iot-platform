from __future__ import annotations

import time

import httpx
import structlog

from . import metrics
from .config import settings
from .db import ingest_reading
from .models import NormalizedReading, TadoZone, normalize_tado_zones
from .mqtt_client import changed_readings

logger = structlog.get_logger()


class TadoPoller:
    """Polls tado-local `/zones` for per-zone heating, setpoint, mode and open-window state.

    Change-only, like the Z2M plugs: a poll every minute would otherwise write four rows
    per zone per minute whether or not anything happened. Liveness therefore lives in
    `ingester_last_tado_update_timestamp_seconds`, set on every successful poll.
    """

    def __init__(self, zones: list[TadoZone]) -> None:
        self._zones = zones
        self._cache: dict[tuple[int, str], tuple[float | None, str | None]] = {}
        self._warned_unmapped: set[int] = set()

    async def poll(self) -> None:
        _start = time.monotonic()
        try:
            async with httpx.AsyncClient(base_url=settings.tado_local_url, timeout=15.0) as client:
                resp = await client.get("/zones")
                resp.raise_for_status()
                payload = resp.json()
        except Exception as exc:
            metrics.tado_poll_errors_total.inc()
            # Metric + log only: ingestion_errors would gain a row a minute for as long
            # as tado-local is down.
            logger.warning("tado_poll_error", error=str(exc))
            return

        self._warn_unmapped(payload)
        fresh = changed_readings(normalize_tado_zones(payload, self._zones), self._cache)
        written = await self._write(fresh)

        metrics.last_tado_update_timestamp_seconds.set(time.time())
        metrics.tado_poll_duration_seconds.observe(time.monotonic() - _start)
        if written:
            logger.info("tado_poll_complete", readings_written=written)

    async def _write(self, readings: list[NormalizedReading]) -> int:
        written = 0
        for reading in readings:
            try:
                await ingest_reading(reading, source="tado")
                written += 1
            except Exception as exc:
                # Forget the value so the next poll retries the write instead of
                # treating it as already recorded.
                self._cache.pop((reading.device_id, reading.property), None)
                metrics.db_errors_total.inc()
                logger.error("tado_ingest_error", device_id=reading.device_id, error=str(exc))
        return written

    def _warn_unmapped(self, payload: dict) -> None:
        mapped = {z.zone_id for z in self._zones}
        for entry in payload.get("zones", []):
            zone_id = entry.get("zone_id")
            if zone_id in mapped or zone_id in self._warned_unmapped:
                continue
            self._warned_unmapped.add(zone_id)
            logger.warning("tado_zone_unmapped", zone_id=zone_id, name=entry.get("name"))
