from __future__ import annotations

import asyncio
import signal
import time
from datetime import datetime, timezone

import structlog
from prometheus_client import start_http_server

from .config import settings
from .exporter import run_archive
from .metrics import archiver_last_run_timestamp, archiver_run_errors_total, archiver_runs_total

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.dev.ConsoleRenderer(),
    ],
)

logger = structlog.get_logger()


def _seconds_until_next_run() -> float:
    """Calculate seconds until the next scheduled archive hour (UTC)."""
    now = datetime.now(timezone.utc)
    target = now.replace(
        hour=settings.archive_schedule_hour, minute=0, second=0, microsecond=0
    )
    if target <= now:
        # Already past today's window, schedule for tomorrow
        from datetime import timedelta
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def main() -> None:
    start_http_server(9100)
    logger.info(
        "archiver_starting",
        archive_after_days=settings.archive_after_days,
        schedule_hour_utc=settings.archive_schedule_hour,
    )

    # Run once on startup to catch up on any missed days
    archiver_runs_total.inc()
    try:
        await run_archive()
        archiver_last_run_timestamp.set(time.time())
    except Exception as exc:
        logger.error("initial_archive_failed", error=str(exc))
        archiver_run_errors_total.inc()

    # Then run daily at the scheduled hour
    while True:
        wait = _seconds_until_next_run()
        logger.info("next_archive_in", seconds=round(wait), hours=round(wait / 3600, 1))
        await asyncio.sleep(wait)

        archiver_runs_total.inc()
        try:
            await run_archive()
            archiver_last_run_timestamp.set(time.time())
        except Exception as exc:
            logger.error("scheduled_archive_failed", error=str(exc))
            archiver_run_errors_total.inc()
            # Wait a bit before retrying to avoid tight loops on persistent errors
            await asyncio.sleep(300)


def _shutdown(loop: asyncio.AbstractEventLoop) -> None:
    logger.info("archiver_shutting_down")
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
        loop.close()
        logger.info("archiver_stopped")
