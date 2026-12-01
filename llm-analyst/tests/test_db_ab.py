import uuid

from src.db import count_claude_today, ensure_llm_ab_runs_table, insert_ab_run


class _FakeConn:
    def __init__(self, fetchval_result=0):
        self.executed = []
        self._fetchval_result = fetchval_result
        self.fetchval_args = None

    async def execute(self, sql, *args):
        self.executed.append((sql, args))

    async def fetchval(self, sql, *args):
        self.fetchval_args = (sql, args)
        return self._fetchval_result


async def test_ensure_table_creates_table_and_indexes():
    conn = _FakeConn()
    await ensure_llm_ab_runs_table(conn)
    joined = " ".join(sql for sql, _ in conn.executed)
    assert "CREATE TABLE IF NOT EXISTS llm_ab_runs" in joined
    assert "idx_llm_ab_runs_provider_ts" in joined
    assert "idx_llm_ab_runs_run_id" in joined


async def test_ensure_table_backfills_cache_columns_on_existing_deployments():
    """CREATE TABLE IF NOT EXISTS is a no-op once the table exists, so new
    columns need their own idempotent ALTER or already-deployed clusters
    silently keep the old schema and every insert fails."""
    conn = _FakeConn()
    await ensure_llm_ab_runs_table(conn)
    joined = " ".join(sql for sql, _ in conn.executed)
    assert "ADD COLUMN IF NOT EXISTS cache_read_tokens" in joined
    assert "ADD COLUMN IF NOT EXISTS cache_write_tokens" in joined


async def test_insert_ab_run_passes_all_columns():
    conn = _FakeConn()
    rid = uuid.uuid4()
    await insert_ab_run(
        conn,
        run_id=rid,
        analysis_type="room_digest",
        provider="local",
        model="phi-3.5",
        room_name="Bucatarie",
        output="hi",
        is_no_insight=False,
        input_tokens=10,
        output_tokens=5,
        latency_ms=123,
        cache_read_tokens=8,
        cache_write_tokens=None,
    )
    sql, args = conn.executed[0]
    assert "INSERT INTO llm_ab_runs" in sql
    assert args == (rid, "room_digest", "local", "phi-3.5", "Bucatarie",
                    "hi", False, 10, 5, 123, 8, None)


async def test_count_claude_today_returns_fetchval():
    conn = _FakeConn(fetchval_result=7)
    n = await count_claude_today(conn)
    assert n == 7
    sql, _ = conn.fetchval_args
    assert "provider = 'claude'" in sql
    assert "date_trunc('day'" in sql
