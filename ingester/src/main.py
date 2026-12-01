from __future__ import annotations

import asyncio
import signal
from datetime import datetime, timezone

import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from prometheus_client import start_http_server

from .battery_poller import BatteryPoller
from .config import settings
from .db import close_pool, ensure_tables, get_pool
from .mqtt_client import run_mqtt_subscriber
from .tado_poller import TadoPoller

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.dev.ConsoleRenderer(),
    ],
)

logger = structlog.get_logger()

INITIAL_RECONNECT_DELAY = 1
MAX_RECONNECT_DELAY = 60

_scheduler: AsyncIOScheduler | None = None


async def main() -> None:
    global _scheduler
    logger.info("ingester_starting")

    start_http_server(9100)
    logger.info("metrics_server_started", port=9100)

    # Initialize DB pool and ensure system-state tables exist
    await get_pool()
    await ensure_tables()

    # Battery poller — fetches battery levels from HC3 REST API every 24h
    poller = BatteryPoller()
    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(
        poller.poll,
        "cron",
        hour=16,
        minute=10,
        id="battery_poller",
    )
    logger.info("battery_poller_scheduled")

    # Tado poller — heating / setpoint / open-window state straight from tado-local
    tado_zones = settings.get_tado_zones()
    if settings.tado_local_url and tado_zones:
        tado = TadoPoller(tado_zones)
        _scheduler.add_job(
            tado.poll,
            "interval",
            seconds=settings.tado_poll_interval_seconds,
            id="tado_poller",
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(timezone.utc),
        )
        logger.info("tado_poller_scheduled", zones=len(tado_zones))
    else:
        logger.info("tado_poller_disabled")
    _scheduler.start()

    # MQTT subscriber with reconnect + exponential backoff
    reconnect_delay = INITIAL_RECONNECT_DELAY
    while True:
        try:
            await run_mqtt_subscriber()
        except Exception as exc:
            from . import metrics
            metrics.mqtt_reconnects_total.inc()
            metrics.mqtt_connected.set(0)
            logger.warning(
                "mqtt_disconnected",
                error=str(exc),
                reconnect_in=reconnect_delay,
            )
            await asyncio.sleep(reconnect_delay)
            reconnect_delay = min(reconnect_delay * 2, MAX_RECONNECT_DELAY)
        else:
            reconnect_delay = INITIAL_RECONNECT_DELAY


def _shutdown(event_loop: asyncio.AbstractEventLoop) -> None:
    logger.info("ingester_shutting_down")
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
    for task in asyncio.all_tasks(event_loop):
        task.cancel()


if __name__ == "__main__":
    loop = asyncio.new_event_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _shutdown, loop)
    try:
        loop.run_until_complete(main())
    except asyncio.CancelledError:
        pass
    finally:
        loop.run_until_complete(close_pool())
        loop.close()
        logger.info("ingester_stopped")
