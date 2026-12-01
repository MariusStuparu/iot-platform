from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import structlog

from . import db, facts
from .config import HC3_DEVICE_TYPE, DeviceConfig, settings
from .device_manager import device_manager
from .models import AcState
from .session_tracker import AcEvent, SessionTracker

logger = structlog.get_logger()

# Module singleton: both the poll loop and the command handler feed the same
# tracker, so a command-triggered transition is not re-emitted by the next poll.
tracker = SessionTracker()

_configs: dict[int, DeviceConfig] | None = None

# register_devices() must succeed before any fact can reference an HC3 device
# (facts.device_id has a foreign key to devices). A single startup attempt is not
# enough: if the DB is briefly unreachable then, every later insert dies on
# ForeignKeyViolationError for the lifetime of the pod. So the poll loop retries
# until it succeeds, and no facts are written for a mapped device until it does.
_registered = False


def _config_for(midea_device_id: int) -> DeviceConfig | None:
    global _configs
    if _configs is None:
        _configs = {cfg.id: cfg for cfg in settings.get_device_configs()}
    return _configs.get(midea_device_id)


async def register_devices() -> None:
    """Upsert HC3 parent devices so facts satisfy the devices foreign key."""
    pool = await db.get_pool()
    async with pool.acquire() as conn:
        for cfg in settings.get_device_configs():
            if cfg.hc3_device_id is None:
                logger.info("hc3_device_unmapped", midea_device_id=cfg.id)
                continue
            await db.ensure_device(
                conn,
                cfg.hc3_device_id,
                cfg.hc3_device_name,
                HC3_DEVICE_TYPE,
                cfg.hc3_room_id,
                cfg.hc3_room_name,
            )
            logger.info("hc3_device_registered", device_id=cfg.hc3_device_id)


async def record(state: AcState) -> None:
    """Feed a state snapshot to the tracker and persist any resulting facts."""
    for event in tracker.observe(state, datetime.now(timezone.utc)):
        await _write(event)


async def _write(event: AcEvent) -> None:
    cfg = _config_for(event.device_id)
    device_name = cfg.hc3_device_name if cfg else "Midea A/C"
    room_name = (cfg.hc3_room_name if cfg else None) or "unknown"
    try:
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            await db.insert_fact(
                conn,
                event.at,
                cfg.hc3_device_id if cfg else None,
                facts.fact_type(event),
                facts.describe(event, device_name, room_name),
                facts.build_metadata(event),
            )
        logger.info(
            "ac_fact_written",
            transition=event.event,
            reason=event.reason,
            mode=event.mode_name,
        )
    except Exception as exc:
        # Matches device_manager's failure handling: log and carry on. The event
        # is lost rather than retried — a crashed poll loop would lose every
        # future event instead of just this one.
        logger.error("ac_fact_write_failed", error=str(exc), transition=event.event)


async def _poll_once() -> None:
    for device_id in device_manager.get_device_ids():
        state = await device_manager.get_state(device_id)
        if state is None:
            # Unreachable (device.online is False after a failed refresh), not
            # off. Skipping leaves the session open so a network blip is never
            # recorded as a stop.
            logger.debug("poll_skipped_unreachable", device_id=device_id)
            continue
        await record(state)


async def poll_loop() -> None:
    global _registered
    while True:
        try:
            if not _registered:
                await register_devices()
                _registered = True
            await _poll_once()
        except Exception as exc:
            logger.error("poll_cycle_failed", error=str(exc))
        await asyncio.sleep(settings.midea_poll_interval)
