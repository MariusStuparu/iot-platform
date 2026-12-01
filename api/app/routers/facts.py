from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..models.fact import Fact
from ..schemas.fact import FactResponse

router = APIRouter(prefix="/facts", tags=["facts"])


@router.get("", response_model=list[FactResponse])
async def list_facts(
    device_id: int | None = Query(None),
    fact_type: str | None = Query(None),
    from_time: datetime | None = Query(None, alias="from"),
    to_time: datetime | None = Query(None, alias="to"),
    limit: int = Query(100, ge=1, le=10000),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Fact)

    if device_id is not None:
        stmt = stmt.where(Fact.device_id == device_id)
    if fact_type is not None:
        stmt = stmt.where(Fact.fact_type == fact_type)
    if from_time is not None:
        stmt = stmt.where(Fact.time >= from_time)
    if to_time is not None:
        stmt = stmt.where(Fact.time <= to_time)

    stmt = stmt.order_by(Fact.time.desc()).limit(limit)

    result = await db.execute(stmt)
    return result.scalars().all()
