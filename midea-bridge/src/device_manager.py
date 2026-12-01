from __future__ import annotations

import asyncio
from typing import cast

import structlog
from msmart.device import AirConditioner

from .config import DeviceConfig, settings
from .models import AcState

logger = structlog.get_logger()


# The mode/swing setters take msmart's IntEnums, not bare ints. get_from_value
# falls back to the enum's DEFAULT for an unrecognised value instead of raising,
# which is what we want for numbers arriving straight off an HTTP request. The
# casts cover its upstream return annotation (the base MideaIntEnum rather than
# the specific subclass).
def _as_mode(value: int) -> AirConditioner.OperationalMode:
    return cast(
        AirConditioner.OperationalMode,
        AirConditioner.OperationalMode.get_from_value(value),
    )


def _as_swing(value: int) -> AirConditioner.SwingMode:
    return cast(
        AirConditioner.SwingMode,
        AirConditioner.SwingMode.get_from_value(value),
    )


class DeviceManager:
    """Manages msmart-ng device connections with per-device locking."""

    def __init__(self) -> None:
        self._devices: dict[int, AirConditioner] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    async def init_devices(self) -> None:
        configs = settings.get_device_configs()
        for cfg in configs:
            await self._init_device(cfg)
        logger.info("devices_initialized", count=len(self._devices))

    async def _init_device(self, cfg: DeviceConfig) -> None:
        device = AirConditioner(ip=cfg.ip, port=cfg.port, device_id=cfg.id)
        try:
            if cfg.token and cfg.key:
                await asyncio.wait_for(device.authenticate(token=cfg.token, key=cfg.key), timeout=15.0)
                logger.info("device_authenticated", device_id=cfg.id, ip=cfg.ip)
            else:
                # Authentication is a V3-only handshake and authenticate()
                # requires both a token and a key — calling it without them
                # raised TypeError, which the except below logged as an auth
                # failure. Devices configured without credentials simply skip it.
                logger.info("device_auth_skipped", device_id=cfg.id, ip=cfg.ip)
        except TimeoutError:
            logger.error("device_auth_timeout", device_id=cfg.id, ip=cfg.ip)
            return
        except Exception as exc:
            logger.error("device_auth_failed", device_id=cfg.id, ip=cfg.ip, error=str(exc))
            return
        self._devices[cfg.id] = device
        self._locks[cfg.id] = asyncio.Lock()

    def get_device_ids(self) -> list[int]:
        return list(self._devices.keys())

    def device_status(self) -> dict[int, bool]:
        """Current connectivity per device, for /health — informational only.

        Deliberately not wired to the HTTP status code: a unit can be
        legitimately powered off or unplugged for long stretches (travel, the
        off season), and both k8s probes in midea-bridge.yaml hit /health —
        gating it on device reachability would crash-loop a perfectly healthy
        pod every time someone turns the A/C off at the wall.
        """
        return {device_id: device.online for device_id, device in self._devices.items()}

    @staticmethod
    def _to_state(device_id: int, device: AirConditioner) -> AcState | None:
        """Snapshot a device's current values into an AcState.

        msmart types power_state and target_temperature as optional because they
        are unset until a refresh populates them. Rather than invent substitutes,
        report no state — callers already treat None as "unreachable" and turn it
        into a 404.
        """
        if device.power_state is None or device.target_temperature is None:
            logger.warning("device_state_incomplete", device_id=device_id)
            return None
        return AcState(
            device_id=device_id,
            power=device.power_state,
            # The mode/swing properties return IntEnums; the wire format is int.
            mode=int(device.operational_mode),
            target_temp=device.target_temperature,
            indoor_temp=device.indoor_temperature,
            outdoor_temp=device.outdoor_temperature,
            fan_speed=int(device.fan_speed),
            swing_mode=int(device.swing_mode),
            humidity=getattr(device, "indoor_humidity", None),
        )

    async def get_state(self, device_id: int) -> AcState | None:
        device = self._devices.get(device_id)
        if not device:
            return None
        async with self._locks[device_id]:
            try:
                await device.refresh()
            except Exception as exc:
                logger.error("device_refresh_failed", device_id=device_id, error=str(exc))
                return None
            # msmart's BaseDevice._send_command() swallows ProtocolError and
            # TimeoutError and returns [], so refresh() does NOT raise on a
            # network failure — it silently no-ops and leaves every property at
            # its previous value. device.online is the only signal that the
            # exchange failed; without this check a stale snapshot would be
            # reported as live, and the poll loop would never skip a blip.
            if not device.online:
                logger.warning("device_offline", device_id=device_id)
                return None
        return self._to_state(device_id, device)

    async def send_command(self, device_id: int, *, power: bool | None = None, mode: int | None = None,
                           target_temp: float | None = None, fan_speed: int | None = None,
                           swing_mode: int | None = None) -> AcState | None:
        device = self._devices.get(device_id)
        if not device:
            return None
        async with self._locks[device_id]:
            if power is not None:
                device.power_state = power
            if mode is not None:
                device.operational_mode = _as_mode(mode)
            if target_temp is not None:
                device.target_temperature = target_temp
            if fan_speed is not None:
                device.fan_speed = fan_speed
            if swing_mode is not None:
                device.swing_mode = _as_swing(swing_mode)
            try:
                await device.apply()
                logger.info("command_sent", device_id=device_id, power=power,
                            mode=mode, target_temp=target_temp)
            except Exception as exc:
                logger.error("command_failed", device_id=device_id, error=str(exc))
                raise
            # apply() cannot raise on a network failure (see get_state), so the
            # assignments above would be read straight back out of the local
            # object and reported as if the unit had confirmed them — turning an
            # unacknowledged "power off" into a permanent ac_stopped fact for a
            # unit that is still running. Report nothing the device did not ack.
            if not device.online:
                logger.error("command_not_acknowledged", device_id=device_id)
                return None
            # Re-read state after apply
            try:
                await device.refresh()
            except Exception:
                pass
            if not device.online:
                logger.error("command_state_unconfirmed", device_id=device_id)
                return None
        return self._to_state(device_id, device)


device_manager = DeviceManager()
