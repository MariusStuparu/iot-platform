"""Unreachability is reported by device.online, never by an exception.

msmart's BaseDevice._send_command() catches ProtocolError and TimeoutError and
returns [], so refresh() and apply() silently no-op on a network failure and
leave every state property at its previous value. These tests pin the online
checks that turn that silence into a None.
"""

import asyncio

from src.device_manager import DeviceManager
from src.models import AcState

DEVICE_ID = 20890720939954


class _FakeAc:
    """Stands in for msmart's AirConditioner: never raises, just goes offline."""

    def __init__(self, *, online: bool = True) -> None:
        self.online = online
        self.power_state = True
        self.operational_mode = 2
        self.target_temperature = 24.0
        self.indoor_temperature = 26.3
        self.outdoor_temperature = 31.0
        self.fan_speed = 102
        self.swing_mode = 0
        self.refreshes = 0
        self.applies = 0

    async def refresh(self):
        self.refreshes += 1

    async def apply(self):
        self.applies += 1


def _manager(device: _FakeAc) -> DeviceManager:
    manager = DeviceManager()
    manager._devices[DEVICE_ID] = device  # type: ignore[assignment]
    manager._locks[DEVICE_ID] = asyncio.Lock()
    return manager


async def test_get_state_returns_a_snapshot_when_the_device_is_online():
    manager = _manager(_FakeAc())
    state = await manager.get_state(DEVICE_ID)
    assert isinstance(state, AcState)
    assert state.power is True
    assert state.mode == 2


async def test_get_state_returns_none_when_the_device_is_offline():
    """refresh() does not raise on a network failure — it leaves stale values.

    Without the online check the caller would receive that stale snapshot and
    treat it as live.
    """
    device = _FakeAc(online=False)
    manager = _manager(device)
    assert await manager.get_state(DEVICE_ID) is None
    assert device.refreshes == 1  # it really did try


async def test_send_command_returns_none_when_the_device_never_acknowledges():
    """The optimistic local assignments must not be reported back as truth.

    Otherwise a power-off sent to an unreachable unit yields a fabricated
    ac_stopped fact for a unit that is still running.
    """
    device = _FakeAc(online=False)
    manager = _manager(device)
    assert await manager.send_command(DEVICE_ID, power=False) is None
    assert device.applies == 1
    # No refresh: the command was already known not to have landed.
    assert device.refreshes == 0


async def test_send_command_returns_the_state_when_the_device_confirms():
    device = _FakeAc()
    manager = _manager(device)
    state = await manager.send_command(DEVICE_ID, power=True, target_temp=22.0)
    assert state is not None
    assert state.target_temp == 22.0
    assert device.applies == 1
    assert device.refreshes == 1


async def test_send_command_returns_none_when_the_device_drops_after_apply():
    """apply() lands, then the post-apply refresh fails — state is unconfirmed."""

    class _DropsAfterApply(_FakeAc):
        async def refresh(self):
            await super().refresh()
            self.online = False

    manager = _manager(_DropsAfterApply())
    assert await manager.send_command(DEVICE_ID, power=True) is None


async def test_unknown_device_returns_none():
    manager = DeviceManager()
    assert await manager.get_state(DEVICE_ID) is None
    assert await manager.send_command(DEVICE_ID, power=True) is None


class TestDeviceStatus:
    def test_reports_online_state_per_device(self):
        manager = _manager(_FakeAc(online=True))
        assert manager.device_status() == {DEVICE_ID: True}

    def test_reports_offline_state_per_device(self):
        manager = _manager(_FakeAc(online=False))
        assert manager.device_status() == {DEVICE_ID: False}

    def test_empty_when_no_devices_initialized(self):
        assert DeviceManager().device_status() == {}
