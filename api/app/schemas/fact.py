from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class FactResponse(BaseModel):
    model_config = {"from_attributes": True, "populate_by_name": True}

    id: int
    time: datetime
    device_id: int | None
    fact_type: str
    description: str | None
    metadata: dict[str, Any] = Field(default={}, validation_alias="metadata_")
