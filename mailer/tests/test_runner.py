from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from src.runner import run_due_reports

TZ = ZoneInfo("Europe/Bucharest")
# 07:00:30 UTC on a 24th: the daily is due, the monthly is not (day != 1).
DAILY_DUE = datetime(2026, 9, 24, 7, 0, 30, tzinfo=timezone.utc)
# 07:31 UTC on the 1st: both are due.
BOTH_DUE = datetime(2026, 9, 1, 7, 31, tzinfo=timezone.utc)


class _FakeConn:
    """Duck-typed asyncpg connection: records SQL, hands back empty result sets.

    Empty results are the interesting case — they exercise the graceful-degradation
    path in the renderer, which is what a real quiet day looks like.
    """

    def __init__(self, *, claims_granted=True, fail_on=None):
        self.executed = []
        self.claims_granted = claims_granted
        self._fail_on = fail_on

    async def execute(self, sql, *args):
        if self._fail_on and self._fail_on in sql:
            raise RuntimeError("database is unhappy")
        self.executed.append((sql, args))

    async def fetchval(self, sql, *args):
        self.executed.append((sql, args))
        return "claimed" if self.claims_granted else None

    async def fetch(self, sql, *args):
        return []

    async def fetchrow(self, sql, *args):
        return None

    @property
    def sql(self):
        return " ".join(sql for sql, _ in self.executed)


class _FakeSender:
    def __init__(self, *, raises=False):
        self.sent = []
        self._raises = raises

    async def send(self, message):
        if self._raises:
            raise RuntimeError("smtp refused")
        self.sent.append(message)


async def _run(conn, sender, now=DAILY_DUE):
    return await run_due_reports(
        conn,
        sender,
        now=now,
        recipients=["me@example.com"],
        sender_address="bot@example.com",
        tz=TZ,
        prefix="[Home]",
        anomaly_limit=15,
        chart_enabled=False,
        plug_ids=None,
        daily_hour=10,  # local; September is UTC+3, so 07:00 UTC
        daily_minute=0,
        monthly_hour=10,
        monthly_minute=30,
        monthly_day=1,
        max_catchup_hours=12,
    )


async def test_happy_path_sends_and_marks():
    conn, sender = _FakeConn(), _FakeSender()
    summary = await _run(conn, sender)
    assert summary.sent == ["daily:2026-09-24"]
    assert summary.failed == [] and summary.skipped == []
    assert len(sender.sent) == 1
    assert "SET sent_at = now()" in conn.sql


async def test_already_claimed_is_skipped_and_nothing_is_sent():
    conn, sender = _FakeConn(claims_granted=False), _FakeSender()
    summary = await _run(conn, sender)
    assert summary.skipped == ["daily:2026-09-24"]
    assert summary.sent == []
    assert sender.sent == []
    assert "SET sent_at = now()" not in conn.sql


async def test_send_failure_releases_the_claim():
    conn, sender = _FakeConn(), _FakeSender(raises=True)
    summary = await _run(conn, sender)
    assert summary.failed == ["daily:2026-09-24"]
    assert summary.sent == []
    assert "DELETE FROM mailer_sent_reports" in conn.sql
    assert "sent_at IS NULL" in conn.sql


async def test_one_failing_report_does_not_suppress_the_other():
    conn, sender = _FakeConn(), _FakeSender(raises=True)
    summary = await _run(conn, sender, now=BOTH_DUE)
    assert sorted(summary.failed) == ["daily:2026-09-01", "monthly:2026-08"]


async def test_both_reports_send_on_the_first_of_the_month():
    conn, sender = _FakeConn(), _FakeSender()
    summary = await _run(conn, sender, now=BOTH_DUE)
    assert sorted(summary.sent) == ["daily:2026-09-01", "monthly:2026-08"]
    assert len(sender.sent) == 2


async def test_mark_sent_failure_does_not_release_the_claim():
    """At-most-once: the mail is already out, so un-claiming would re-send it."""
    conn, sender = _FakeConn(fail_on="SET sent_at"), _FakeSender()
    try:
        await _run(conn, sender)
    except RuntimeError:
        pass
    assert len(sender.sent) == 1
    assert "DELETE FROM mailer_sent_reports" not in conn.sql


async def test_nothing_due_sends_nothing():
    conn, sender = _FakeConn(), _FakeSender()
    summary = await _run(conn, sender, now=datetime(2026, 9, 24, 6, 0, tzinfo=timezone.utc))
    assert summary.sent == [] and summary.skipped == [] and summary.failed == []
    assert sender.sent == []


async def test_dry_run_sender_records_without_a_socket():
    from src.smtp import LoggingSender

    conn, sender = _FakeConn(), LoggingSender()
    summary = await _run(conn, sender)
    assert summary.sent == ["daily:2026-09-24"]
    assert len(sender.sent) == 1
