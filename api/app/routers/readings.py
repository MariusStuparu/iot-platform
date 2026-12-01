from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..models.reading import SensorReading
from ..schemas.reading import ReadingResponse

router = APIRouter(prefix="/readings", tags=["readings"])


@router.get("", response_model=list[ReadingResponse])
async def list_readings(
    device_id: int | None = Query(None),
    property: str | None = Query(None, alias="property"),
    from_time: datetime | None = Query(None, alias="from"),
    to_time: datetime | None = Query(None, alias="to"),
    limit: int = Query(100, ge=1, le=10000),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(SensorReading)

    if device_id is not None:
        stmt = stmt.where(SensorReading.device_id == device_id)
    if property is not None:
        stmt = stmt.where(SensorReading.property == property)
    if from_time is not None:
        stmt = stmt.where(SensorReading.time >= from_time)
    if to_time is not None:
        stmt = stmt.where(SensorReading.time <= to_time)

    stmt = stmt.order_by(SensorReading.time.desc()).limit(limit)

    result = await db.execute(stmt)
    return result.scalars().all()


@router.get("/latest", response_model=list[ReadingResponse])
async def latest_readings(db: AsyncSession = Depends(get_db)):
    # Latest reading per device using DISTINCT ON
    result = await db.execute(
        text("""
            SELECT DISTINCT ON (device_id)
                time, device_id, property, value_num, value_text, unit
            FROM sensor_readings
            ORDER BY device_id, time DESC
        """)
    )
    rows = result.fetchall()
    return [
        ReadingResponse(
            time=row[0],
            device_id=row[1],
            property=row[2],
            value_num=row[3],
            value_text=row[4],
            unit=row[5],
        )
        for row in rows
    ]
