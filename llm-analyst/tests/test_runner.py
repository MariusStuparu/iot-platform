import asyncio
import uuid

import pytest

import src.runner as runner
from src.providers import GenResult


class _FakeConn:
    def __init__(self):
        self.rows = []

    async def execute(self, sql, *args):
        self.rows.append((sql, args))


class _FakeLocal:
    name = "local"
    model = "phi-3.5"

    def __init__(self, text):
        self._text = text

    async def generate(self, system, user, max_tokens):
        return GenResult(self._text, "local", "phi-3.5", 10, 5, 12)


@pytest.fixture(autouse=True)
def _reset_queue(monkeypatch):
    runner._queue = None
    yield
    runner._queue = None


async def test_run_generation_returns_local_text_and_logs(monkeypatch):
    monkeypatch.setattr(runner.settings, "claude_enabled", False)
    monkeypatch.setattr(runner, "_local", _FakeLocal("the digest"))
    conn = _FakeConn()
    outcome = await runner.run_generation(
        conn, analysis_type="room_digest", system="s", user="u",
        max_tokens=256, room_name="Bucatarie",
    )
    assert outcome.text == "the digest"
    # run_id is the only key linking the fact to its A/B pair
    assert isinstance(outcome.run_id, uuid.UUID)
    # local A/B row written, carrying the same run_id
    ab_rows = [args for sql, args in conn.rows if "INSERT INTO llm_ab_runs" in sql]
    assert ab_rows
    assert outcome.run_id in ab_rows[0]
    # nothing enqueued when disabled
    assert runner._queue is None


async def test_run_generation_enqueues_when_enabled(monkeypatch):
    monkeypatch.setattr(runner.settings, "claude_enabled", True)
    monkeypatch.setattr(runner.settings, "claude_queue_maxsize", 8)
    monkeypatch.setattr(runner, "_local", _FakeLocal("NO_INSIGHT"))
    conn = _FakeConn()
    outcome = await runner.run_generation(
        conn, analysis_type="anomaly_check", system="s", user="u", max_tokens=256,
    )
    q = runner.get_queue()
    assert q.qsize() == 1
    job = q.get_nowait()
    assert job.analysis_type == "anomaly_check"
    assert job.system == "s"
    # the shadow job must carry the run_id the caller will store on the fact
    assert job.run_id == outcome.run_id


async def test_run_generation_drops_on_full_queue(monkeypatch):
    monkeypatch.setattr(runner.settings, "claude_enabled", True)
    monkeypatch.setattr(runner.settings, "claude_queue_maxsize", 1)
    monkeypatch.setattr(runner, "_local", _FakeLocal("x"))
    skipped = []
    monkeypatch.setattr(
        runner.metrics.claude_budget_skipped_total, "labels",
        lambda reason: type("C", (), {"inc": lambda self: skipped.append(reason)})(),
    )
    conn = _FakeConn()
    # fill the queue (maxsize 1) then overflow
    await runner.run_generation(conn, analysis_type="a", system="s", user="u", max_tokens=1)
    await runner.run_generation(conn, analysis_type="a", system="s", user="u", max_tokens=1)
    assert "queue_full" in skipped
