from sqlalchemy import BigInteger, Column, DateTime, Float, Integer, MetaData, Text
from sqlalchemy.orm import DeclarativeBase


class _ViewBase(DeclarativeBase):
    """Separate base for read-only continuous-aggregate views.
    Kept out of Base.metadata so Alembic never tries to manage them."""
    metadata = MetaData()


class TempHourAvg(_ViewBase):
    __tablename__ = "temp_hour_avg"
    hour         = Column(DateTime(timezone=True), primary_key=True)
    device_id    = Column(Integer, primary_key=True)
    device_name  = Column(Text)
    room_name    = Column(Text)
    avg_value    = Column(Float)
    min_value    = Column(Float)
    max_value    = Column(Float)
    sample_count = Column(BigInteger)


class ExteriorSensors(_ViewBase):
    __tablename__ = "exterior_sensors"
    hour            = Column(DateTime(timezone=True), primary_key=True)
    device_id       = Column(Integer, primary_key=True)
    device_name     = Column(Text)
    device_type     = Column(Text)
    room_name       = Column(Text)
    avg_value       = Column(Float)
    min_value       = Column(Float)
    max_value       = Column(Float)
    sample_count    = Column(BigInteger)
    bool_true_count = Column(BigInteger)


class WindDirectionHourly(_ViewBase):
    __tablename__ = "wind_direction_hourly"
    hour          = Column(DateTime(timezone=True), primary_key=True)
    device_id     = Column(Integer, primary_key=True)
    device_name   = Column(Text)
    room_name     = Column(Text)
    avg_direction = Column(Float)  # circular (vector) mean bearing, [0, 360)
    sample_count  = Column(BigInteger)


class BatteriesDrain(_ViewBase):
    __tablename__ = "batteries_drain"
    day          = Column(DateTime(timezone=True), primary_key=True)
    device_id    = Column(Integer, primary_key=True)
    device_name  = Column(Text)
    room_name    = Column(Text)
    avg_value    = Column(Float)
    daily_drain  = Column(Float)
    sample_count = Column(BigInteger)


class PlugPowerHourly(_ViewBase):
    __tablename__ = "plug_power_hourly"
    hour         = Column(DateTime(timezone=True), primary_key=True)
    device_id    = Column(Integer, primary_key=True)
    device_name  = Column(Text)
    room_name    = Column(Text)
    avg_power    = Column(Float)
    min_power    = Column(Float)
    max_power    = Column(Float)
    sample_count = Column(BigInteger)


class MotionHourly(_ViewBase):
    __tablename__ = "motion_hourly"
    hour         = Column(DateTime(timezone=True), primary_key=True)
    device_id    = Column(Integer, primary_key=True)
    device_name  = Column(Text)
    room_name    = Column(Text)
    sample_count = Column(BigInteger)


class HueLightsHourly(_ViewBase):
    __tablename__ = "hue_lights_hourly"
    hour           = Column(DateTime(timezone=True), primary_key=True)
    device_id      = Column(Integer, primary_key=True)
    device_name    = Column(Text)
    room_name      = Column(Text)
    on_count       = Column(BigInteger)
    off_count      = Column(BigInteger)
    avg_brightness = Column(Float)
    max_brightness = Column(Float)
    sample_count   = Column(BigInteger)
