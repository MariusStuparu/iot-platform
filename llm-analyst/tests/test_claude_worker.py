import uuid

import pytest

import src.claude_worker as worker
from src.providers import ClaudeRefusal, GenResult
from src.runner import ClaudeJob
from src.throttle import RateLimiter


class _FakeConn:
    def __init__(self, count_today=0):
        self.rows = []
        self._count = count_today

    async def execute(self, sql, *args):
        self.rows.append((sql, args))

    async def fetchval(self, sql, *args):
        return self._count


class _FakeClaude:
    name = "claude"
    model = "claude-haiku-4-5"

    def __init__(self, result=None, exc=None):
        self._result = result
        self._exc = exc
        self.calls = 0

    async def generate(self, system, user, max_tokens):
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return self._result


def _job():
    return ClaudeJob(uuid.uuid4(), "room_digest", "Bucatarie", "sys", "user", 256)


def _limiter():
    # near-instant clock so acquire never really waits
    return RateLimiter(rpm=5, itpm=10_000, otpm=4_000,
                       now=lambda: 0.0, sleep=lambda s: _noop())


async def _noop():
    return None


async def test_process_job_inserts_claude_row(monkeypatch):
    conn = _FakeConn(count_today=0)
    monkeypatch.setattr(worker.settings, "claude_daily_request_cap", 50)
    claude = _FakeClaude(result=GenResult("claude text", "claude", "claude-haiku-4-5", 100, 20, 30))
    await worker.process_job(_job(), conn, _limiter(), claude)
    assert claude.calls == 1
    assert any("INSERT INTO llm_ab_runs" in sql for sql, _ in conn.rows)


async def test_process_job_skips_when_cap_reached(monkeypatch):
    conn = _FakeConn(count_today=50)
    monkeypatch.setattr(worker.settings, "claude_daily_request_cap", 50)
    claude = _FakeClaude(result=GenResult("x", "claude", "m", 1, 1, 1))
    skipped = []
    monkeypatch.setattr(
        worker.metrics.claude_budget_skipped_total, "labels",
        lambda reason: type("C", (), {"inc": lambda self: skipped.append(reason)})(),
    )
    await worker.process_job(_job(), conn, _limiter(), claude)
    assert claude.calls == 0
    assert "daily_cap" in skipped


async def test_process_job_swallows_errors(monkeypatch):
    conn = _FakeConn(count_today=0)
    monkeypatch.setattr(worker.settings, "claude_daily_request_cap", 50)
    claude = _FakeClaude(exc=ClaudeRefusal("refused"))
    errors = []
    monkeypatch.setattr(worker.metrics.claude_errors_total, "inc", lambda: errors.append(1))
    # must NOT raise
    await worker.process_job(_job(), conn, _limiter(), claude)
    assert errors == [1]
    # no claude row written on failure
    assert not any("INSERT INTO llm_ab_runs" in sql for sql, _ in conn.rows)


async def test_process_job_skips_when_call_too_large(monkeypatch):
    conn = _FakeConn(count_today=0)
    monkeypatch.setattr(worker.settings, "claude_daily_request_cap", 50)
    claude = _FakeClaude(result=GenResult("x", "claude", "m", 1, 1, 1))
    skipped = []
    monkeypatch.setattr(
        worker.metrics.claude_budget_skipped_total, "labels",
        lambda reason: type("C", (), {"inc": lambda self: skipped.append(reason)})(),
    )
    # otpm=1 is smaller than the job's reserved output (256) -> BudgetTooLarge
    tiny = RateLimiter(rpm=5, itpm=10_000, otpm=1, now=lambda: 0.0, sleep=lambda s: _noop())
    await worker.process_job(_job(), conn, tiny, claude)
    assert claude.calls == 0  # never hit the API
    assert "budget_too_large" in skipped
    assert not any("INSERT INTO llm_ab_runs" in sql for sql, _ in conn.rows)
