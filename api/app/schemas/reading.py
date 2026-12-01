from datetime import datetime

from pydantic import BaseModel


class ReadingResponse(BaseModel):
    model_config = {"from_attributes": True}

    time: datetime
    device_id: int
    property: str
    value_num: float | None
    value_text: str | None
    unit: str | None


class ReadingQueryParams(BaseModel):
    device_id: int | None = None
    property: str | None = None
    from_time: datetime | None = None
    to_time: datetime | None = None
    limit: int = 100
