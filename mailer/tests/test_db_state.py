from src.db import (
    claim_report,
    ensure_report_log_table,
    mark_report_sent,
    release_report,
)


class _FakeConn:
    def __init__(self, fetchval_result=None):
        self.executed = []
        self._fetchval_result = fetchval_result
        self.fetchval_args = None

    async def execute(self, sql, *args):
        self.executed.append((sql, args))

    async def fetchval(self, sql, *args):
        self.fetchval_args = (sql, args)
        return self._fetchval_result


def _joined(conn):
    return " ".join(sql for sql, _ in conn.executed)


async def test_ensure_table_is_idempotent_and_keyed_on_period():
    conn = _FakeConn()
    await ensure_report_log_table(conn)
    sql = _joined(conn)
    assert "CREATE TABLE IF NOT EXISTS mailer_sent_reports" in sql
    assert "PRIMARY KEY (report_type, period_key)" in sql


async def test_claim_uses_on_conflict_do_nothing():
    conn = _FakeConn(fetchval_result="2026-09-24")
    assert await claim_report(conn, "daily", "2026-09-24") is True
    sql, args = conn.fetchval_args
    assert "ON CONFLICT (report_type, period_key) DO NOTHING" in sql
    assert "RETURNING" in sql
    assert args == ("daily", "2026-09-24")


async def test_claim_returns_false_when_already_taken():
    conn = _FakeConn(fetchval_result=None)
    assert await claim_report(conn, "daily", "2026-09-24") is False


async def test_release_refuses_to_unclaim_a_delivered_report():
    """The guard that stops a crash after mark_report_sent re-sending the email."""
    conn = _FakeConn()
    await release_report(conn, "daily", "2026-09-24")
    sql = _joined(conn)
    assert "DELETE FROM mailer_sent_reports" in sql
    assert "sent_at IS NULL" in sql


async def test_mark_sent_records_recipients_and_subject():
    conn = _FakeConn()
    await mark_report_sent(conn, "monthly", "2026-08", "a@example.com", "[Home] Energy report")
    sql, args = conn.executed[0]
    assert "SET sent_at = now()" in sql
    assert args == ("monthly", "2026-08", "a@example.com", "[Home] Energy report")
