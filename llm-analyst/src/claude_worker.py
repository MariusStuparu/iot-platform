from __future__ import annotations

import time
from typing import TYPE_CHECKING

import asyncpg
import structlog

from . import metrics
from .config import settings
from .db import count_claude_today, insert_ab_run
from .providers import ClaudeProvider, prompt_token_split
from .runner import ClaudeJob, get_queue
from .throttle import BudgetTooLarge, RateLimiter, estimate_input_tokens
from .verdict import is_no_insight

if TYPE_CHECKING:
    from .db import DBConnection

logger = structlog.get_logger()


async def process_job(
    job: ClaudeJob,
    conn: DBConnection,
    limiter: RateLimiter,
    provider: ClaudeProvider,
) -> None:
    """Process one Claude shadow job. Never raises — failures are logged + counted."""
    used = await count_claude_today(conn)
    remaining = settings.claude_daily_request_cap - used
    metrics.claude_daily_budget_remaining.set(max(remaining, 0))
    if remaining <= 0:
        metrics.claude_budget_skipped_total.labels(reason="daily_cap").inc()
        logger.info("claude_job_skipped", reason="daily_cap", used=used)
        return

    est_in = estimate_input_tokens(job.system, job.user)
    _wait_start = time.monotonic()
    try:
        entry = await limiter.acquire(est_input_tokens=est_in, reserved_output=job.max_tokens)
    except BudgetTooLarge as exc:
        # A single call too large to ever fit is a sizing/budget skip, not an API error.
        metrics.claude_budget_skipped_total.labels(reason="budget_too_large").inc()
        logger.warning("claude_job_too_large", run_id=str(job.run_id), error=str(exc))
        return
    metrics.claude_throttle_wait_seconds.observe(time.monotonic() - _wait_start)

    try:
        result = await provider.generate(job.system, job.user, job.max_tokens)
    except Exception as exc:  # ClaudeRefusal, API errors, network — never propagate
        # Keep the reservation as the conservative estimate; the request may have
        # consumed quota even on failure.
        limiter.record(entry, est_in, job.max_tokens)
        metrics.claude_errors_total.inc()
        logger.warning("claude_job_failed", run_id=str(job.run_id), error=repr(exc))
        return

    limiter.record(entry, result.input_tokens or est_in, result.output_tokens or 0)
    metrics.claude_requests_total.inc()
    metrics.provider_generation_seconds.labels(
        analysis_type=job.analysis_type, provider="claude"
    ).observe(result.latency_ms / 1000)

    cached, uncached = prompt_token_split(result)
    metrics.record_prompt_tokens(
        "claude", cached, uncached, result.cache_write_tokens or 0
    )

    await insert_ab_run(
        conn,
        run_id=job.run_id,
        analysis_type=job.analysis_type,
        provider="claude",
        model=result.model,
        room_name=job.room_name,
        output=result.text,
        is_no_insight=is_no_insight(result.text),
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=result.latency_ms,
        cache_read_tokens=result.cache_read_tokens,
        cache_write_tokens=result.cache_write_tokens,
    )
    logger.info("claude_job_complete", run_id=str(job.run_id), analysis_type=job.analysis_type)


async def claude_consumer(pool: asyncpg.Pool) -> None:
    """Single consumer: drains the queue sequentially so rate limiting is race-free."""
    limiter = RateLimiter(rpm=settings.claude_rpm, itpm=settings.claude_itpm, otpm=settings.claude_otpm)
    provider = ClaudeProvider()
    queue = get_queue()
    logger.info("claude_consumer_started", rpm=settings.claude_rpm,
                itpm=settings.claude_itpm, otpm=settings.claude_otpm)
    while True:
        job = await queue.get()
        try:
            async with pool.acquire() as conn:
                await process_job(job, conn, limiter, provider)
        except Exception as exc:
            logger.error("claude_consumer_error", error=repr(exc))
        finally:
            queue.task_done()
