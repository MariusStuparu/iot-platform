from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..models.device import Device
from ..models.reading import SensorReading
from ..schemas.device import DeviceResponse, DeviceDetailResponse, LatestReading

router = APIRouter(prefix="/devices", tags=["devices"])


@router.get("", response_model=list[DeviceResponse])
async def list_devices(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Device).order_by(Device.last_seen.desc()))
    return result.scalars().all()


@router.get("/{device_id}", response_model=DeviceDetailResponse)
async def get_device(device_id: int, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Device).where(Device.device_id == device_id))
    device = result.scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")

    # Get latest reading per property using DISTINCT ON
    readings_result = await db.execute(
        select(SensorReading)
        .where(SensorReading.device_id == device_id)
        .order_by(SensorReading.property, SensorReading.time.desc())
        .distinct(SensorReading.property)
    )
    readings = readings_result.scalars().all()

    latest = [
        LatestReading(
            property=r.property,
            value_num=r.value_num,
            value_text=r.value_text,
            unit=r.unit,
            time=r.time,
        )
        for r in readings
    ]

    return DeviceDetailResponse(
        device_id=device.device_id,
        device_name=device.device_name,
        device_type=device.device_type,
        room_id=device.room_id,
        room_name=device.room_name,
        first_seen=device.first_seen,
        last_seen=device.last_seen,
        latest_readings=latest,
    )
