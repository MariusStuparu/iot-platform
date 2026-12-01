from collections.abc import Sequence
from datetime import date, datetime, timezone
from typing import TypeVar

from fastapi import APIRouter, Depends, Path
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..models.aggregates import (
    BatteriesDrain,
    ExteriorSensors,
    HueLightsHourly,
    MotionHourly,
    PlugPowerHourly,
    TempHourAvg,
    WindDirectionHourly,
)
from ..schemas.aggregates import AggregatesResponse

router = APIRouter(prefix="/aggregates", tags=["aggregates"])


_RowT = TypeVar("_RowT")


async def _fetch(
    db: AsyncSession,
    model: type[_RowT],
    time_col,
    from_dt: datetime,
    limit: int,
) -> Sequence[_RowT]:
    result = await db.execute(
        select(model)
        .where(time_col >= from_dt)
        .order_by(time_col.asc())
        .limit(limit)
    )
    return result.scalars().all()


@router.get(
    "/hourly/from/{from_date}/limit/{limit}",
    response_model=AggregatesResponse,
    summary="All hourly aggregates",
    description=(
        "Returns all continuous-aggregate views (temperature, exterior, batteries, "
        "plug power, motion, lights) for rows on or after from_date."
    ),
)
async def hourly_aggregates(
    from_date: date = Path(..., description="Start date inclusive (YYYY-MM-DD)"),
    limit: int = Path(..., ge=1, le=50_000, description="Max rows per view"),
    db: AsyncSession = Depends(get_db),
):
    from_dt = datetime(from_date.year, from_date.month, from_date.day, tzinfo=timezone.utc)

    temperature = await _fetch(db, TempHourAvg,      TempHourAvg.hour,      from_dt, limit)
    exterior    = await _fetch(db, ExteriorSensors,   ExteriorSensors.hour,  from_dt, limit)
    batteries   = await _fetch(db, BatteriesDrain,    BatteriesDrain.day,    from_dt, limit)
    plug_power  = await _fetch(db, PlugPowerHourly,   PlugPowerHourly.hour,  from_dt, limit)
    motion      = await _fetch(db, MotionHourly,      MotionHourly.hour,     from_dt, limit)
    lights      = await _fetch(db, HueLightsHourly,   HueLightsHourly.hour,  from_dt, limit)
    wind_dir    = await _fetch(db, WindDirectionHourly, WindDirectionHourly.hour, from_dt, limit)

    # These are ORM rows, not response schemas — pydantic coerces them via
    # from_attributes on _HourlyBase. model_validate states that conversion
    # explicitly; the plain constructor performs it too, but its signature
    # claims to want already-built schema objects, which these aren't.
    return AggregatesResponse.model_validate(
        {
            "temperature": temperature,
            "exterior": exterior,
            "batteries": batteries,
            "plug_power": plug_power,
            "motion": motion,
            "lights": lights,
            "wind_direction": wind_dir,
        }
    )