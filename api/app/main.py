from __future__ import annotations

from prometheus_fastapi_instrumentator import Instrumentator

import asyncio
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import settings
from .database import init_db, close_db
from .routers import health, devices, readings, facts, llm_insights, aggregates
from .services.fact_engine import FactEngine

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.dev.ConsoleRenderer(),
    ],
)

logger = structlog.get_logger()


async def _run_fact_engine(engine: FactEngine, interval: int) -> None:
    while True:
        try:
            await engine.evaluate()
        except Exception as exc:
            logger.error("fact_engine_cycle_error", error=str(exc))
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    logger.info("database_initialized")

    # Start fact engine background task
    fact_engine = FactEngine(settings.rules_file)
    task = asyncio.create_task(
        _run_fact_engine(fact_engine, settings.fact_engine_interval)
    )
    logger.info("fact_engine_started", interval=settings.fact_engine_interval)

    yield

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    await close_db()
    logger.info("shutdown_complete")


app = FastAPI(
    title="IoT Sensor Platform API",
    description="Query and analyze IoT sensor data from Fibaro HC3",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_methods=["GET"],
    allow_headers=["*"],
)

# Expose app to Prometheus
Instrumentator().instrument(app).expose(app)

app.include_router(health.router)
app.include_router(devices.router)
app.include_router(readings.router)
app.include_router(facts.router)
app.include_router(llm_insights.router)
app.include_router(aggregates.router)
