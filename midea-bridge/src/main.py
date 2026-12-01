from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

import structlog
import uvicorn
from fastapi import FastAPI, HTTPException

from . import db, poller
from .config import settings
from .device_manager import device_manager
from .models import AcState, CommandRequest, CommandResponse

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.dev.ConsoleRenderer(),
    ],
)

logger = structlog.get_logger()


async def _startup() -> None:
    try:
        await device_manager.init_devices()
    except Exception as exc:
        # A malformed MIDEA_DEVICES entry raises here (DeviceConfig is
        # keyword-only). Without this, the task dies silently and the exception
        # is not retrieved until shutdown, while /health keeps returning 200.
        logger.error("device_init_failed", error=str(exc), exc_info=True)
        raise
    # HC3 device registration lives inside the poll loop, which retries it every
    # cycle until it succeeds — see poller._registered.
    await poller.poll_loop()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    task = asyncio.create_task(_startup())
    logger.info("midea_bridge_started", status="initializing_devices")
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            # If init_devices() or poll_loop() died, close_pool() below must
            # still run — otherwise the pool leaks on every shutdown that
            # follows a startup crash.
            logger.error("startup_task_failed", error=str(exc))
        await db.close_pool()
        logger.info("midea_bridge_stopping")


app = FastAPI(title="Midea AC Bridge", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, object]:
    return {"status": "ok", "devices": device_manager.device_status()}


@app.get("/devices")
async def list_devices() -> dict[str, list[int]]:
    return {"devices": device_manager.get_device_ids()}


@app.get("/devices/{device_id}/state")
async def get_state(device_id: int) -> AcState:
    state = await device_manager.get_state(device_id)
    if state is None:
        raise HTTPException(status_code=404, detail=f"Device {device_id} not found or unreachable")
    return state


@app.post("/devices/{device_id}/command")
async def send_command(device_id: int, cmd: CommandRequest) -> CommandResponse:
    if device_id not in device_manager.get_device_ids():
        raise HTTPException(status_code=404, detail=f"Device {device_id} not found")
    try:
        state = await device_manager.send_command(
            device_id,
            power=cmd.power,
            mode=cmd.mode,
            target_temp=cmd.target_temp,
            fan_speed=cmd.fan_speed,
            swing_mode=cmd.swing_mode,
        )
    except Exception as exc:
        return CommandResponse(success=False, error=str(exc))
    if state is None:
        # The unit never confirmed the command (msmart applies silently and
        # leaves the local object holding the values we just assigned). Telling
        # HC3 success=True here would also fabricate a session fact for a
        # transition that never happened — so report the failure instead.
        raise HTTPException(
            status_code=502,
            detail=f"Device {device_id} did not acknowledge the command (unreachable)",
        )
    await poller.record(state)
    return CommandResponse(success=True, state=state)


if __name__ == "__main__":
    uvicorn.run(
        "src.main:app",
        host=settings.host,
        port=settings.port,
        log_level="info",
    )
