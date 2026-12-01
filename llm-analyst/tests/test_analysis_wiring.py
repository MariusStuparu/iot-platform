import uuid

import src.analysis as analysis
from src.db import RecentFact
from src.runner import GenOutcome
from datetime import datetime, timezone


class _FakeConn:
    async def fetch(self, *a, **k):
        return []
    async def execute(self, *a, **k):
        return None


async def test_anomaly_uses_run_generation(monkeypatch):
    captured = {}

    async def fake_run_generation(conn, *, analysis_type, system, user, max_tokens, room_name=None):
        captured["analysis_type"] = analysis_type
        captured["room_name"] = room_name
        # so it short-circuits without insert_fact
        return GenOutcome(text="NO_INSIGHT", run_id=uuid.uuid4())

    monkeypatch.setattr(analysis, "run_generation", fake_run_generation)
    monkeypatch.setattr(
        analysis, "fetch_recent_facts",
        lambda *a, **k: _coro([RecentFact("motion", "x", datetime.now(timezone.utc))]),
    )
    monkeypatch.setattr(analysis, "fetch_room_temperatures", lambda *a, **k: _coro([]))
    monkeypatch.setattr(analysis, "fetch_exterior_readings", lambda *a, **k: _coro([]))

    await analysis.run_anomaly_check(_FakeConn())
    assert captured["analysis_type"] == "anomaly_check"


async def test_anomaly_records_run_id_in_fact_metadata(monkeypatch):
    """run_id must reach fact metadata — it is the join key to the A/B shadow run."""
    run_id = uuid.uuid4()
    captured = {}

    async def fake_run_generation(conn, *, analysis_type, system, user, max_tokens, room_name=None):
        return GenOutcome(text="Kitchen ran warm overnight.", run_id=run_id)

    async def fake_insert_fact(conn, *, fact_type, description, metadata, device_id=None):
        captured["fact_type"] = fact_type
        captured["metadata"] = metadata
        captured["description"] = description

    monkeypatch.setattr(analysis, "run_generation", fake_run_generation)
    monkeypatch.setattr(analysis, "insert_fact", fake_insert_fact)
    monkeypatch.setattr(
        analysis, "fetch_recent_facts",
        lambda *a, **k: _coro([RecentFact("motion", "x", datetime.now(timezone.utc))]),
    )
    monkeypatch.setattr(analysis, "fetch_room_temperatures", lambda *a, **k: _coro([]))
    monkeypatch.setattr(analysis, "fetch_exterior_readings", lambda *a, **k: _coro([]))

    await analysis.run_anomaly_check(_FakeConn())

    assert captured["fact_type"] == "llm_anomaly_insight"
    assert captured["description"] == "Kitchen ran warm overnight."
    assert captured["metadata"]["run_id"] == str(run_id)
    # existing metadata must survive alongside it
    assert captured["metadata"]["source"] == "anomaly_check"


async def _coro(value):
    return value


async def test_anomaly_excludes_routine_fact_types(monkeypatch):
    """Hourly avg/exterior readings are status, not alerts — they must not reach the prompt."""
    captured = {}

    async def fake_fetch_recent_facts(conn, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(analysis, "fetch_recent_facts", fake_fetch_recent_facts)
    await analysis.run_anomaly_check(_FakeConn())

    excluded = set(captured["exclude_types"])
    assert {"avg_temperature", "exterior_temperature", "exterior_pressure",
            "exterior_humidity", "exterior_luminosity"} <= excluded


async def test_fetch_recent_facts_passes_exclusions_to_sql():
    from src.db import fetch_recent_facts

    class _Capture:
        async def fetch(self, sql, *args):
            self.sql, self.args = sql, args
            return []

    conn = _Capture()
    await fetch_recent_facts(conn, hours=2, limit=30, exclude_types=["avg_temperature"])
    assert ["avg_temperature"] in [list(a) for a in conn.args if isinstance(a, (list, tuple))]
    assert "ALL(" in conn.sql


async def test_battery_analysis_sends_no_anomaly_section(monkeypatch):
    from datetime import date
    from src.db import BatteryStatus

    captured = {}

    async def fake_run_generation(conn, *, analysis_type, system, user, max_tokens, room_name=None):
        captured["user"], captured["system"] = user, system
        return GenOutcome(text="NO_INSIGHT", run_id=uuid.uuid4())

    async def fake_status(conn, **kwargs):
        return [BatteryStatus("DOOR main", 67, "Hol intrare", 77.0, 0.03, 2064.0, date(2032, 5, 29))]

    monkeypatch.setattr(analysis, "run_generation", fake_run_generation)
    monkeypatch.setattr(analysis, "fetch_battery_status", fake_status)
    await analysis.run_battery_analysis(_FakeConn())

    assert "anomal" not in captured["user"].lower()
    assert "replace by 2032-05-29" in captured["user"]
