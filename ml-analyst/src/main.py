from __future__ import annotations

import asyncio
import signal

import structlog
from prometheus_client import start_http_server

from .config import settings
from .db import close_pool, get_pool
from .inference import (
    run_anomaly_detection,
    run_battery_forecast,
    run_energy_forecast,
    run_thermal_assessment,
)
from .model_store import ModelStore

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.dev.ConsoleRenderer(),
    ],
)

logger = structlog.get_logger()


async def _inference_loop(store: ModelStore) -> None:
    interval = settings.inference_interval_minutes * 60

    # Wait one interval before the first run to let data accumulate
    await asyncio.sleep(interval)

    while True:
        models = store.get_models()
        pool = await get_pool()
        async with pool.acquire() as conn:
            try:
                await run_anomaly_detection(conn, models)
            except Exception as exc:
                from . import metrics
                metrics.inference_errors_total.inc()
                logger.error("inference_failed", error=str(exc))
            # Separate try: a forecast failure must not suppress anomaly detection,
            # and vice versa.
            try:
                await run_energy_forecast(conn, models)
            except Exception as exc:
                from . import metrics
                metrics.inference_errors_total.inc()
                logger.error("energy_forecast_failed", error=str(exc))
            try:
                await run_battery_forecast(conn)
            except Exception as exc:
                from . import metrics
                metrics.inference_errors_total.inc()
                logger.error("battery_forecast_failed", error=str(exc))
            try:
                await run_thermal_assessment(conn)
            except Exception as exc:
                from . import metrics
                metrics.inference_errors_total.inc()
                logger.error("thermal_assessment_failed", error=str(exc))

        await asyncio.sleep(interval)


async def main() -> None:
    logger.info(
        "ml_analyst_starting",
        inference_interval_minutes=settings.inference_interval_minutes,
        models_prefix=settings.models_prefix,
        anomaly_threshold=settings.anomaly_threshold,
    )

    start_http_server(9100)
    logger.info("metrics_server_started", port=9100)

    store = ModelStore()
    store.load_at_startup()

    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(_inference_loop(store))
    except* Exception as eg:
        for exc in eg.exceptions:
            logger.error("loop_failed", error=str(exc))


def _shutdown(loop: asyncio.AbstractEventLoop) -> None:
    logger.info("ml_analyst_shutting_down")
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
        logger.info("ml_analyst_stopped")
