from __future__ import annotations

from pydantic import BaseModel

MODE_NAMES: dict[int, str] = {1: "auto", 2: "cool", 3: "dry", 4: "heat", 5: "fan"}
FAN_SPEED_NAMES: dict[int, str] = {20: "silent", 40: "low", 60: "medium", 80: "high", 100: "full"}


def mode_name(mode: int) -> str:
    return MODE_NAMES.get(mode, "unknown")


def fan_speed_name(fan_speed: int) -> str:
    if fan_speed == 102:
        return "auto"
    return FAN_SPEED_NAMES.get(fan_speed, str(fan_speed))


class AcState(BaseModel):
    device_id: int
    power: bool
    mode: int  # 1=auto, 2=cool, 3=dry, 4=heat, 5=fan
    target_temp: float
    # Nullable like outdoor_temp: msmart leaves indoor_temperature unset until
    # the device actually reports one, so a fresh device has no reading yet.
    indoor_temp: float | None = None
    outdoor_temp: float | None = None
    fan_speed: int  # 0..102 (auto=102)
    swing_mode: int
    humidity: int | None = None

    @property
    def mode_name(self) -> str:
        return mode_name(self.mode)

    @property
    def fan_speed_name(self) -> str:
        return fan_speed_name(self.fan_speed)


class CommandRequest(BaseModel):
    power: bool | None = None
    mode: int | None = None
    target_temp: float | None = None
    fan_speed: int | None = None
    swing_mode: int | None = None


class CommandResponse(BaseModel):
    success: bool
    state: AcState | None = None
    error: str | None = None
