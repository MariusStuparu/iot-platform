import asyncio
import json
from datetime import datetime, timezone

from src import db as db_module
from src.db import ensure_device, insert_fact

T0 = datetime(2026, 7, 30, 12, 0, 0, tzinfo=timezone.utc)


class _FakeConn:
    def __init__(self):
        self.executed = []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))


async def test_ensure_device_upserts_on_conflict():
    """Device 109 does not exist in devices, and facts.device_id has an FK to
    it — without this upsert every insert fails."""
    conn = _FakeConn()
    await ensure_device(conn, 109, "Midea A/C", "MISC", 219, "Sufragerie")
    sql, args = conn.executed[0]
    assert "INSERT INTO devices" in sql
    assert "ON CONFLICT (device_id) DO UPDATE" in sql
    assert args == (109, "Midea A/C", "MISC", 219, "Sufragerie")


async def test_insert_fact_serialises_metadata_as_jsonb():
    conn = _FakeConn()
    await insert_fact(conn, T0, 109, "ac_started", "desc", {"mode_name": "cool"})
    sql, args = conn.executed[0]
    assert "INSERT INTO facts" in sql
    assert "$5::jsonb" in sql
    assert args[0] == T0
    assert args[1] == 109
    assert args[2] == "ac_started"
    assert args[3] == "desc"
    assert json.loads(args[4]) == {"mode_name": "cool"}


async def test_insert_fact_accepts_null_device_id():
    conn = _FakeConn()
    await insert_fact(conn, T0, None, "ac_stopped", "desc", {})
    _, args = conn.executed[0]
    assert args[1] is None


async def test_get_pool_creates_exactly_one_pool_under_concurrency(monkeypatch):
    """get_pool() is a check-then-await-then-set singleton. Two coroutines
    racing past the None check (startup registration and an early inbound
    command) would each create a pool, and the second assignment would leak the
    first — hence the double-checked lock this pins."""
    created: list[dict] = []

    async def _create_pool(**kwargs):
        created.append(kwargs)
        await asyncio.sleep(0)  # a real suspension point, so both callers race
        return object()

    monkeypatch.setattr(db_module.asyncpg, "create_pool", _create_pool)
    monkeypatch.setattr(db_module, "_pool", None)

    first, second = await asyncio.gather(db_module.get_pool(), db_module.get_pool())

    assert len(created) == 1
    assert first is second
