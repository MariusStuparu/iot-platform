from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import structlog
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .config import settings
from .mqtt_listener import get_latest, is_mqtt_connected, run_mqtt_listener

logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_mqtt_loop())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def _mqtt_loop() -> None:
    while True:
        try:
            await run_mqtt_listener()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("mqtt_connection_lost", error=str(exc))
            await asyncio.sleep(5)


app = FastAPI(title="Weather Bridge", lifespan=lifespan)


@app.get("/livez")
async def livez():
    return {"status": "ok"}


@app.get("/health")
async def health():
    if not is_mqtt_connected():
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "detail": "MQTT broker not connected"},
        )
    _, updated_at = get_latest()
    return {
        "status": "ok",
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


@app.get("/api/weather/latest")
async def weather_latest():
    latest, updated_at = get_latest()
    if latest is None:
        return JSONResponse(
            status_code=503,
            content={"status": "waiting", "detail": "No data received yet"},
        )
    return {
        "status": "ok",
        "updated_at": updated_at.isoformat() if updated_at else None,
        **latest,
    }


def main() -> None:
    uvicorn.run(
        "src.main:app",
        host="0.0.0.0",
        port=settings.http_port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
