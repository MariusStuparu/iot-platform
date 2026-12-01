from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog

from . import metrics
from .config import settings
from .db import insert_ab_run
from .providers import LocalProvider, prompt_token_split
from .verdict import is_no_insight

if TYPE_CHECKING:
    from .db import DBConnection

logger = structlog.get_logger()

_local = LocalProvider()
_queue: asyncio.Queue | None = None


@dataclass(frozen=True, slots=True)
class GenOutcome:
    """Canonical generation result plus the id pairing it with its Claude shadow."""

    text: str
    run_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class ClaudeJob:
    run_id: uuid.UUID
    analysis_type: str
    room_name: str | None
    system: str
    user: str
    max_tokens: int


def get_queue() -> asyncio.Queue:
    global _queue
    if _queue is None:
        _queue = asyncio.Queue(maxsize=settings.claude_queue_maxsize)
    return _queue


async def run_generation(
    conn: DBConnection,
    *,
    analysis_type: str,
    system: str,
    user: str,
    max_tokens: int,
    room_name: str | None = None,
) -> GenOutcome:
    """Run the local provider (canonical), log it, optionally enqueue a Claude shadow.

    Returns the run_id alongside the text so callers can record it in fact
    metadata — it is the only key linking a stored insight to its A/B pair.
    """
    run_id = uuid.uuid4()
    local = await _local.generate(system, user, max_tokens)
    no_insight = is_no_insight(local.text)

    metrics.provider_generation_seconds.labels(
        analysis_type=analysis_type, provider="local"
    ).observe(local.latency_ms / 1000)

    cached, uncached = prompt_token_split(local)
    metrics.record_prompt_tokens("local", cached, uncached, 0)

    await insert_ab_run(
        conn,
        run_id=run_id,
        analysis_type=analysis_type,
        provider="local",
        model=local.model,
        room_name=room_name,
        output=local.text,
        is_no_insight=no_insight,
        input_tokens=local.input_tokens,
        output_tokens=local.output_tokens,
        latency_ms=local.latency_ms,
        cache_read_tokens=local.cache_read_tokens,
        cache_write_tokens=local.cache_write_tokens,
    )

    if settings.claude_enabled:
        job = ClaudeJob(
            run_id=run_id,
            analysis_type=analysis_type,
            room_name=room_name,
            system=system,
            user=user,
            max_tokens=max_tokens,
        )
        try:
            get_queue().put_nowait(job)
        except asyncio.QueueFull:
            metrics.claude_budget_skipped_total.labels(reason="queue_full").inc()
            logger.warning("claude_job_dropped", reason="queue_full", run_id=str(run_id))

    return GenOutcome(text=local.text, run_id=run_id)
