from datetime import datetime

from pydantic import BaseModel


class DeviceResponse(BaseModel):
    model_config = {"from_attributes": True}

    device_id: int
    device_name: str
    device_type: str
    room_id: int | None
    room_name: str | None
    first_seen: datetime
    last_seen: datetime


class LatestReading(BaseModel):
    property: str
    value_num: float | None
    value_text: str | None
    unit: str | None
    time: datetime


class DeviceDetailResponse(DeviceResponse):
    latest_readings: list[LatestReading] = []
