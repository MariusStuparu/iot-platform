from __future__ import annotations

import asyncio
import signal
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import structlog
from prometheus_client import start_http_server

from .config import settings
from .analysis import run_anomaly_check, run_battery_analysis, run_room_digests, run_room_thermal
from .claude_worker import claude_consumer
from .db import close_pool, ensure_llm_ab_runs_table, get_pool

if TYPE_CHECKING:
    from .db import DBConnection

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.dev.ConsoleRenderer(),
    ],
)

logger = structlog.get_logger()


def _seconds_until(hour: int, minute: int = 0, now: datetime | None = None) -> float:
    now = now or datetime.now(timezone.utc)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def _daily_loop(
    hour: int,
    name: str,
    runner_coro: Callable[[DBConnection], Awaitable[None]],
) -> None:
    """Run a single analysis once per day at the given UTC hour."""
    while True:
        wait = _seconds_until(hour)
        logger.info("next_run_in", analysis=name, seconds=round(wait), hours=round(wait / 3600, 1))
        await asyncio.sleep(wait)
        pool = await get_pool()
        async with pool.acquire() as conn:
            try:
                await runner_coro(conn)
            except Exception as exc:
                logger.error("daily_analysis_failed", analysis=name, error=str(exc))


async def _anomaly_loop() -> None:
    """Run anomaly checks every `anomaly_interval_minutes`, aligned to a minute offset."""
    interval = settings.anomaly_interval_minutes * 60
    # Align first run to the next :offset / :offset+30 so it never coincides with the dailies.
    now = datetime.now(timezone.utc)
    offsets = sorted({settings.anomaly_minute_offset % 60,
                      (settings.anomaly_minute_offset + 30) % 60})
    waits = []
    for off in offsets:
        target = now.replace(minute=off, second=0, microsecond=0)
        if target <= now:
            target += timedelta(hours=1)
        waits.append((target - now).total_seconds())
    await asyncio.sleep(min(waits))

    while True:
        pool = await get_pool()
        async with pool.acquire() as conn:
            try:
                await run_anomaly_check(conn)
            except Exception as exc:
                logger.error("anomaly_check_failed", error=str(exc))
        await asyncio.sleep(interval)


async def main() -> None:
    logger.info(
        "llm_analyst_starting",
        digest_hour_utc=settings.digest_hour_utc,
        thermal_hour_utc=settings.thermal_hour_utc,
        battery_hour_utc=settings.battery_hour_utc,
        anomaly_interval_minutes=settings.anomaly_interval_minutes,
        claude_enabled=settings.claude_enabled,
        model_path=settings.model_path,
    )

    start_http_server(9100)
    logger.info("metrics_server_started", port=9100)

    # Pre-load the model at startup so we fail fast if the file is missing
    from .llm import get_model
    get_model()

    pool = await get_pool()
    async with pool.acquire() as conn:
        # Idempotently ensure the A/B table exists (owned solely by llm-analyst)
        await ensure_llm_ab_runs_table(conn)
        # Run initial digest on startup to catch up
        try:
            await run_room_digests(conn)
        except Exception as exc:
            logger.error("initial_room_digests_failed", error=str(exc))

    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(_daily_loop(settings.digest_hour_utc, "room_digest", run_room_digests))
            tg.create_task(_daily_loop(settings.thermal_hour_utc, "room_thermal", run_room_thermal))
            tg.create_task(_daily_loop(settings.battery_hour_utc, "battery", run_battery_analysis))
            tg.create_task(_anomaly_loop())
            if settings.claude_enabled:
                tg.create_task(claude_consumer(pool))
    except* Exception as eg:
        for exc in eg.exceptions:
            logger.error("loop_failed", error=str(exc))


def _shutdown(loop: asyncio.AbstractEventLoop) -> None:
    logger.info("llm_analyst_shutting_down")
    for task in asyncio.all_tasks(loop):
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
        logger.info("llm_analyst_stopped")
