import asyncio
import socket

from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..database import get_db

router = APIRouter()


def _check_tcp(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@router.get("/health")
async def health(response: Response, db: AsyncSession = Depends(get_db)):
    # Check DB
    db_ok = False
    try:
        await db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        pass

    # Check MQTT broker (TCP connect)
    mqtt_ok = await asyncio.to_thread(
        _check_tcp, settings.mqtt_broker, settings.mqtt_port
    )

    healthy = db_ok and mqtt_ok
    if not healthy:
        response.status_code = 503
    return {
        "status": "healthy" if healthy else "degraded",
        "database": "ok" if db_ok else "error",
        "mqtt_broker": "ok" if mqtt_ok else "error",
    }
