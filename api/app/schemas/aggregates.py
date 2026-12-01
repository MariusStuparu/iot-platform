from datetime import datetime

from pydantic import BaseModel, Field


class _HourlyBase(BaseModel):
    model_config = {"from_attributes": True}
    time:         datetime = Field(validation_alias="hour")
    device_id:    int
    device_name:  str
    room_name:    str | None
    sample_count: int | None


class TemperatureHourly(_HourlyBase):
    avg_value: float | None
    min_value: float | None
    max_value: float | None


class ExteriorSensorsHourly(_HourlyBase):
    device_type:     str | None
    avg_value:       float | None
    min_value:       float | None
    max_value:       float | None
    bool_true_count: int | None


class WindDirectionHourly(_HourlyBase):
    avg_direction: float | None


class BatteriesDrain(BaseModel):
    model_config = {"from_attributes": True}
    time:         datetime = Field(validation_alias="day")
    device_id:    int
    device_name:  str
    room_name:    str | None
    avg_value:    float | None
    daily_drain:  float | None
    sample_count: int | None


class PlugPowerHourly(_HourlyBase):
    avg_power: float | None
    min_power: float | None
    max_power: float | None


class MotionHourly(_HourlyBase):
    pass  # sample_count is the event count, already in _HourlyBase


class HueLightsHourly(_HourlyBase):
    on_count:       int | None
    off_count:      int | None
    avg_brightness: float | None
    max_brightness: float | None


class AggregatesResponse(BaseModel):
    temperature: list[TemperatureHourly]
    exterior:    list[ExteriorSensorsHourly]
    batteries:   list[BatteriesDrain]
    plug_power:  list[PlugPowerHourly]
    motion:      list[MotionHourly]
    lights:      list[HueLightsHourly]
    wind_direction: list[WindDirectionHourly]