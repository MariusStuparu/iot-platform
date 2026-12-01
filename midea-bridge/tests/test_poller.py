import asyncio
from datetime import datetime, timezone

import pytest

from src import poller
from src.device_manager import DeviceManager
from src.models import AcState

DEVICE_ID = 20890720939954


class _FakeAc:
    """msmart's AirConditioner never raises on a network failure — it just
    flips `online` to False and leaves the previous values in place."""

    def __init__(self) -> None:
        self.online = True
        self.power_state = True
        self.operational_mode = 2
        self.target_temperature = 24.0
        self.indoor_temperature = 26.3
        self.outdoor_temperature = 31.0
        self.fan_speed = 102
        self.swing_mode = 0

    async def refresh(self):
        pass

    async def apply(self):
        pass


def _state(power: bool, mode: int = 2) -> AcState:
    return AcState(
        device_id=DEVICE_ID,
        power=power,
        mode=mode,
        target_temp=24.0,
        indoor_temp=26.3,
        outdoor_temp=31.0,
        fan_speed=102,
        swing_mode=0,
    )


class _FakeConn:
    def __init__(self):
        self.executed = []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))


class _FakeAcquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


class _FakePool:
    def __init__(self, conn):
        self._conn = conn

    def acquire(self):
        return _FakeAcquire(self._conn)


@pytest.fixture(autouse=True)
def fresh_tracker(monkeypatch):
    """poller's module singletons — reset them between tests."""
    from src.session_tracker import SessionTracker

    monkeypatch.setattr(poller, "tracker", SessionTracker())
    monkeypatch.setattr(poller, "_configs", None)
    monkeypatch.setattr(poller, "_registered", False)


async def test_record_writes_a_fact_on_power_on(monkeypatch):
    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _async(_FakePool(conn)))
    await poller.record(_state(power=False))  # baseline
    await poller.record(_state(power=True))
    assert len(conn.executed) == 1
    sql, args = conn.executed[0]
    assert "INSERT INTO facts" in sql
    assert args[2] == "ac_started"


async def test_record_stamps_facts_with_event_at_not_wall_clock(monkeypatch):
    """A mode change emits a stop/start pair in one `record()` call;
    `SessionTracker._offset()` gives them microsecond-separated `at` values
    so llm-analyst's `ORDER BY f.time DESC` is deterministic. That guarantee
    lives entirely in `event.at` — if `_write()` ever stamped with wall-clock
    time instead, the separation would be silently lost. The clock is frozen
    so a regression to wall-clock reads as *identical* timestamps rather than
    merely "probably still increasing because real time passed"."""
    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _async(_FakePool(conn)))

    frozen = datetime(2026, 7, 30, 12, 0, 0, tzinfo=timezone.utc)

    class _FrozenClock:
        @staticmethod
        def now(tz=None):
            return frozen

    monkeypatch.setattr(poller, "datetime", _FrozenClock)

    await poller.record(_state(power=False))  # baseline
    await poller.record(_state(power=True, mode=2))
    await poller.record(_state(power=True, mode=4))  # mode change: stop + start

    assert len(conn.executed) == 3
    _, stop_args = conn.executed[1]
    _, start_args = conn.executed[2]
    assert stop_args[2] == "ac_stopped"
    assert start_args[2] == "ac_started"
    assert stop_args[0] != start_args[0]
    assert stop_args[0] < start_args[0]


async def test_record_survives_a_database_failure(monkeypatch):
    """A failed write must not crash the poll loop — the event is dropped."""
    async def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(poller.db, "get_pool", _boom)
    await poller.record(_state(power=False))
    await poller.record(_state(power=True))  # must not raise


async def test_poll_loop_skips_unreachable_devices(monkeypatch):
    """A network blip must not emit a stop.

    Driven through a real DeviceManager and a device that reports
    `online == False`, because that — not an exception, and not a None from
    msmart — is the only way a failed exchange is signalled: refresh() catches
    ProtocolError/TimeoutError internally and leaves the stale values in place.
    """
    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _async(_FakePool(conn)))

    device = _FakeAc()
    manager = DeviceManager()
    manager._devices[DEVICE_ID] = device
    manager._locks[DEVICE_ID] = asyncio.Lock()
    monkeypatch.setattr(poller, "device_manager", manager)

    await poller._poll_once()  # baseline: powered on, online
    device.online = False
    await poller._poll_once()
    await poller._poll_once()
    assert conn.executed == []

    # Back online, still running: the session was never closed, so there is
    # nothing to report — no stop during the blip, no spurious restart after it.
    device.online = True
    await poller._poll_once()
    assert conn.executed == []


async def test_register_devices_upserts_mapped_devices_only(monkeypatch):
    import json

    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _async(_FakePool(conn)))
    monkeypatch.setattr(
        poller.settings, "midea_devices",
        json.dumps([
            {"id": 1, "ip": "a", "hc3_device_id": 109, "hc3_room_id": 219,
             "hc3_room_name": "Sufragerie"},
            {"id": 2, "ip": "b"},
        ]),
    )
    await poller.register_devices()
    assert len(conn.executed) == 1
    _, args = conn.executed[0]
    assert args == (109, "Midea A/C", "MISC", 219, "Sufragerie")


async def test_an_unacknowledged_command_does_not_leak_a_stop_into_the_poll_loop(
    monkeypatch,
):
    """send_command assigns the requested values onto the local device object
    before calling apply(). If apply() silently fails (offline) those values
    stay there, and a later refresh() that also silently fails leaves them in
    place — so a poll that trusted the object would read the unconfirmed
    power=False and write ac_stopped for a unit that is still running."""
    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _async(_FakePool(conn)))

    device = _FakeAc()
    manager = DeviceManager()
    manager._devices[DEVICE_ID] = device
    manager._locks[DEVICE_ID] = asyncio.Lock()
    monkeypatch.setattr(poller, "device_manager", manager)

    await poller._poll_once()  # baseline: running

    device.online = False
    assert await manager.send_command(DEVICE_ID, power=False) is None
    assert device.power_state is False  # the optimistic local assignment

    await poller._poll_once()
    assert conn.executed == []


class _StopLoop(Exception):
    """Breaks out of poll_loop's infinite while from the patched sleep."""


async def test_poll_loop_retries_registration_until_it_succeeds(monkeypatch):
    """A DB outage at startup must not disable fact writing for the pod's life.

    register_devices() upserts the HC3 parent that facts.device_id references.
    If it is attempted once and fails, every later insert dies on the foreign
    key — there is no device_id NULL fallback, because the mapping comes from
    MIDEA_DEVICES and is found whether or not the upsert landed.
    """
    registrations: list[int] = []
    polls: list[int] = []
    cycles: list[int] = []

    async def _register():
        registrations.append(1)
        if len(registrations) == 1:
            raise RuntimeError("db down")

    async def _poll_once():
        polls.append(1)

    async def _sleep(_seconds):
        # Bounded by cycle count, not by the assertion under test, so a
        # regression fails the test instead of hanging the suite.
        cycles.append(1)
        if len(registrations) >= 2 or len(cycles) >= 5:
            raise _StopLoop

    monkeypatch.setattr(poller, "register_devices", _register)
    monkeypatch.setattr(poller, "_poll_once", _poll_once)
    monkeypatch.setattr(poller.asyncio, "sleep", _sleep)

    with pytest.raises(_StopLoop):
        await poller.poll_loop()

    assert len(registrations) == 2  # retried after the failure
    assert polls == [1]  # the failed cycle polled nothing; the next one did
    assert poller._registered is True  # and it is not retried a third time


async def test_poll_loop_does_not_re_register_once_successful(monkeypatch):
    registrations: list[int] = []

    async def _register():
        registrations.append(1)

    async def _poll_once():
        pass

    async def _sleep(_seconds):
        raise _StopLoop  # one cycle is enough

    monkeypatch.setattr(poller, "register_devices", _register)
    monkeypatch.setattr(poller, "_poll_once", _poll_once)
    monkeypatch.setattr(poller.asyncio, "sleep", _sleep)
    monkeypatch.setattr(poller, "_registered", True)

    with pytest.raises(_StopLoop):
        await poller.poll_loop()
    assert registrations == []


def _async(value):
    """Wrap a plain value in an awaitable, for stubbing async functions."""
    async def _inner():
        return value

    return _inner()
