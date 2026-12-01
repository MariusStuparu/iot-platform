"""End-to-end coverage of the HTTP surface.

Without these, deleting `await poller.record(state)` from send_command — the
whole point of the command-side fact path — leaves the suite green.

httpx.ASGITransport does not run the lifespan, so no devices are initialised and
no poll loop starts; device_manager is replaced with a fake instead.
"""

import httpx
import pytest

from src import main, poller
from src.models import AcState

DEVICE_ID = 20890720939954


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


class _FakeManager:
    """device_manager stand-in. `result` None means the unit never confirmed."""

    def __init__(self, result: AcState | None):
        self._result = result
        self.commands: list[dict] = []

    def get_device_ids(self) -> list[int]:
        return [DEVICE_ID]

    async def send_command(self, device_id: int, **kwargs) -> AcState | None:
        self.commands.append({"device_id": device_id, **kwargs})
        return self._result

    def device_status(self) -> dict[int, bool]:
        return {DEVICE_ID: self._result is not None}


@pytest.fixture(autouse=True)
def fresh_tracker(monkeypatch):
    from src.session_tracker import SessionTracker

    monkeypatch.setattr(poller, "tracker", SessionTracker())
    monkeypatch.setattr(poller, "_configs", None)
    monkeypatch.setattr(poller, "_registered", False)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://bridge"
    )


async def test_command_writes_a_fact_when_the_device_confirms(monkeypatch):
    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _pool(conn))
    manager = _FakeManager(_state(power=True))
    monkeypatch.setattr(main, "device_manager", manager)

    poller.tracker.observe(_state(power=False), _now())  # baseline: unit is off

    async with _client() as client:
        response = await client.post(
            f"/devices/{DEVICE_ID}/command", json={"power": True}
        )

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["state"]["power"] is True
    assert manager.commands[0]["power"] is True
    assert len(conn.executed) == 1
    sql, args = conn.executed[0]
    assert "INSERT INTO facts" in sql
    assert args[2] == "ac_started"


async def test_command_to_an_offline_unit_writes_no_fact_and_fails(monkeypatch):
    """The unit never acknowledged, so HC3 must not be told success=True and no
    ac_stopped may be invented for a unit that is very possibly still running."""
    conn = _FakeConn()
    monkeypatch.setattr(poller.db, "get_pool", lambda: _pool(conn))
    monkeypatch.setattr(main, "device_manager", _FakeManager(None))

    poller.tracker.observe(_state(power=True), _now())  # baseline: unit is on

    async with _client() as client:
        response = await client.post(
            f"/devices/{DEVICE_ID}/command", json={"power": False}
        )

    assert response.status_code == 502
    assert "did not acknowledge" in response.json()["detail"]
    assert conn.executed == []


async def test_command_to_an_unknown_device_is_404(monkeypatch):
    monkeypatch.setattr(main, "device_manager", _FakeManager(_state(power=True)))
    async with _client() as client:
        response = await client.post("/devices/1/command", json={"power": True})
    assert response.status_code == 404


async def test_command_reports_a_raised_failure_without_crashing(monkeypatch):
    class _Raises(_FakeManager):
        async def send_command(self, device_id, **kwargs):
            raise RuntimeError("socket exploded")

    monkeypatch.setattr(main, "device_manager", _Raises(None))
    async with _client() as client:
        response = await client.post(
            f"/devices/{DEVICE_ID}/command", json={"power": True}
        )
    assert response.status_code == 200
    assert response.json() == {
        "success": False,
        "state": None,
        "error": "socket exploded",
    }


async def test_health_is_ok_with_no_devices_initialized():
    """ASGITransport skips the lifespan (see module docstring), so the real
    device_manager singleton has no devices — this is what /health reports
    before startup finishes, not an error case."""
    async with _client() as client:
        assert (await client.get("/health")).json() == {"status": "ok", "devices": {}}


async def test_health_reports_device_connectivity(monkeypatch):
    monkeypatch.setattr(main, "device_manager", _FakeManager(_state(power=True)))
    async with _client() as client:
        body = (await client.get("/health")).json()
    assert body == {"status": "ok", "devices": {str(DEVICE_ID): True}}


def _now():
    from datetime import datetime, timezone

    return datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc)


def _pool(conn):
    async def _inner():
        return _FakePool(conn)

    return _inner()
