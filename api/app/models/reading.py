from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from . import Base


class SensorReading(Base):
    """Maps to sensor_readings hypertable.

    No actual PK in the DB, but SQLAlchemy requires one for the mapper.
    We use (time, device_id, property) as a composite primary key workaround.

    Declared with Mapped[]/mapped_column (like Device) rather than bare Column():
    with bare Column, instance attributes type as Column[str] rather than str, so
    every read of `r.property` was an error at the call site. `property` still
    passes its column name explicitly — it shadows the builtin, so the DB name
    must not be left to inference.
    """

    __tablename__ = "sensor_readings"

    time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, nullable=False
    )
    device_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("devices.device_id"), primary_key=True, nullable=False
    )
    property: Mapped[str] = mapped_column(
        "property", Text, primary_key=True, nullable=False
    )
    value_num: Mapped[float | None] = mapped_column(Float, nullable=True)
    value_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str | None] = mapped_column(Text, nullable=True)
