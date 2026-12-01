from datetime import datetime, timezone

from src.queries import (
    CARRY_FORWARD_CAP_HOURS,
    BatteryStatus,
    fetch_anomaly_insights,
    fetch_appliance_energy,
    fetch_battery_insight,
    fetch_battery_status,
    fetch_event_counts,
    fetch_ml_anomalies,
    fetch_monthly_trend,
    fetch_room_narratives,
)

START = datetime(2026, 9, 23, 7, 0, tzinfo=timezone.utc)
END = datetime(2026, 9, 24, 7, 0, tzinfo=timezone.utc)


class _FakeConn:
    def __init__(self, rows=None, row=None):
        self._rows = rows or []
        self._row = row
        self.calls = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return self._rows

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        return self._row


def _sql(conn):
    return conn.calls[0][0]


def _args(conn):
    return conn.calls[0][1]


async def test_anomaly_insights_bounded_by_window():
    conn = _FakeConn(rows=[{"time": START, "description": "quiet", "fact_count": 3}])
    out = await fetch_anomaly_insights(conn, START, END)
    assert _args(conn) == (START, END)
    assert out[0].fact_count == 3


async def test_ml_anomalies_order_worst_first():
    """score is decision_function: more negative is more anomalous, so ASC is correct."""
    conn = _FakeConn(rows=[])
    await fetch_ml_anomalies(conn, START, END, 15)
    sql = _sql(conn)
    assert "ORDER BY score ASC NULLS LAST" in sql
    assert r"LIKE 'ml\_anomaly\_%'" in sql
    assert _args(conn) == (START, END, 15)


async def test_ml_anomalies_collapse_repeats_per_device():
    """ml-analyst re-writes the same detection every run; 13 identical rows would
    fill the table and push every other device past `limit`."""
    conn = _FakeConn(rows=[])
    await fetch_ml_anomalies(conn, START, END, 15)
    sql = _sql(conn)
    assert "DISTINCT ON (f.fact_type, f.device_id)" in sql
    assert "COUNT(*) OVER (PARTITION BY f.fact_type, f.device_id)" in sql
    # The inner ORDER BY must lead with the DISTINCT ON keys, then worst score.
    assert "ORDER BY f.fact_type, f.device_id, (f.metadata->>'score')::float8 ASC" in sql


async def test_ml_anomaly_occurrences_round_trip():
    conn = _FakeConn(
        rows=[
            {
                "fact_type": "ml_anomaly_battery",
                "time": START,
                "description": "d",
                "device_id": 91,
                "device_name": "MOTION kitchen",
                "room_name": "Bucatarie",
                "score": -0.133,
                "occurrences": 13,
            }
        ]
    )
    out = await fetch_ml_anomalies(conn, START, END, 15)
    assert out[0].occurrences == 13


async def test_ml_anomalies_fall_back_to_device_id_when_unnamed():
    conn = _FakeConn(rows=[])
    await fetch_ml_anomalies(conn, START, END, 5)
    assert "COALESCE(d.device_name" in _sql(conn)


async def test_battery_insight_takes_the_latest_only():
    conn = _FakeConn(row={"time": START, "description": "ok", "device_count": 9, "low_count": 1})
    out = await fetch_battery_insight(conn, START, END)
    assert out is not None and out.low_count == 1
    assert "LIMIT 1" in _sql(conn)


async def test_battery_insight_returns_none_when_absent():
    conn = _FakeConn(row=None)
    assert await fetch_battery_insight(conn, START, END) is None


async def test_battery_status_reads_the_ml_forecast():
    conn = _FakeConn(rows=[])
    await fetch_battery_status(conn)
    sql = _sql(conn)
    assert "ml_forecast_battery" in sql and "replace_by' IS NOT NULL" in sql
    assert "batteries_drain" not in sql  # no rate derived here any more
    assert _args(conn) == (2,)


async def test_battery_status_sorts_soonest_first():
    from datetime import date

    conn = _FakeConn(rows=[
        {"device_id": 108, "device_name": "FLOOD kitchen", "room_name": "Bucatarie", "avg_level": 60.0,
         "daily_drain": 0.56, "days_remaining": 88.0, "replace_by": date(2026, 12, 31)},
        {"device_id": 47, "device_name": "MOTION kitchen", "room_name": "Bucatarie", "avg_level": 35.0,
         "daily_drain": 1.06, "days_remaining": 23.0, "replace_by": date(2026, 10, 27)},
    ])
    out = await fetch_battery_status(conn)
    assert [b.device_id for b in out] == [47, 108]


async def test_room_narratives_dedupe_per_room():
    conn = _FakeConn(rows=[])
    await fetch_room_narratives(conn, START, END)
    sql = _sql(conn)
    assert "DISTINCT ON (fact_type, metadata->>'room_name')" in sql
    assert "ORDER BY fact_type, metadata->>'room_name', time DESC" in sql
    assert _args(conn)[2] == ["llm_room_digest", "llm_room_thermal"]


async def test_event_counts_exclude_llm_facts():
    conn = _FakeConn(rows=[{"fact_type": "avg_temperature", "n": 12}])
    out = await fetch_event_counts(conn, START, END)
    assert r"NOT LIKE 'llm\_%'" in _sql(conn)
    assert out[0].n == 12


async def test_appliance_energy_carries_the_last_wattage_into_idle_hours():
    """Ingestion is on-change-only, so an empty hour means "unchanged", not zero."""
    conn = _FakeConn(rows=[])
    await fetch_appliance_energy(conn, START, END, START, None)
    sql = _sql(conn)
    assert "time_bucket_gapfill('1 hour', hour)" in sql
    assert "locf(last(last_power, hour))" in sql
    assert "/ 1000.0" in sql
    assert _args(conn) == (START, END, START, None)


async def test_appliance_energy_caps_the_carry_forward():
    """A plug removed from the circuit must stop accruing energy, not carry forever."""
    conn = _FakeConn(rows=[])
    await fetch_appliance_energy(conn, START, END, START, None)
    sql = _sql(conn)
    assert f"INTERVAL '{CARRY_FORWARD_CAP_HOURS} hours'" in sql
    assert "locf(last(hour, hour))" in sql


async def test_appliance_energy_takes_names_from_devices_not_the_aggregate():
    """The aggregate snapshots device_name per bucket, so a rename would split rows."""
    conn = _FakeConn(rows=[])
    await fetch_appliance_energy(conn, START, END, START, None)
    sql = _sql(conn)
    assert "JOIN devices d ON d.device_id = w.device_id" in sql
    assert "d.device_name" in sql
    assert "p.device_name" not in sql


async def test_appliance_energy_passes_device_filter_when_given():
    conn = _FakeConn(rows=[])
    await fetch_appliance_energy(conn, START, END, START, [181, 185])
    assert _args(conn)[3] == [181, 185]


async def test_trend_drops_months_that_are_mostly_unmeasured():
    conn = _FakeConn(rows=[])
    await fetch_monthly_trend(conn, START, END, "Europe/Bucharest")
    sql = _sql(conn)
    assert "hours_unknown::float8 / NULLIF(hours_total, 0) < 0.1" in sql


async def test_monthly_trend_survives_null_sum():
    conn = _FakeConn(rows=[{"month_local": START, "kwh": None}])
    out = await fetch_monthly_trend(conn, START, END, "Europe/Bucharest")
    assert out[0].kwh == 0.0
    assert _args(conn)[2] == "Europe/Bucharest"
