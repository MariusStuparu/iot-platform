from __future__ import annotations

from prometheus_client import Counter, Histogram, Gauge

analysis_runs_total = Counter(
    "llm_analysis_runs_total",
    "LLM analysis function invocations",
    ["analysis_type"],  # "room_digest", "room_thermal", "battery", "anomaly_check"
)
insights_written_total = Counter(
    "llm_insights_written_total",
    "LLM insight facts written to DB",
    ["fact_type"],  # "llm_room_digest", "llm_room_thermal", "llm_battery_insight", "llm_anomaly_insight"
)
no_insight_responses_total = Counter(
    "llm_no_insight_responses_total",
    "Analysis runs that returned NO_INSIGHT",
    ["analysis_type"],
)
analysis_errors_total = Counter(
    "llm_analysis_errors_total",
    "Unhandled errors in analysis functions",
    ["analysis_type"],
)

# Claude A/B arm metrics
provider_generation_seconds = Histogram(
    "llm_provider_generation_seconds",
    "Generation wall time per analysis type and provider",
    ["analysis_type", "provider"],  # provider: local | claude
    buckets=[0.5, 1, 2, 5, 10, 30, 60, 120, 300],
)
claude_requests_total = Counter(
    "llm_claude_requests_total",
    "Successful Claude API generations",
)
claude_errors_total = Counter(
    "llm_claude_errors_total",
    "Claude API calls that errored or were refused",
)
claude_budget_skipped_total = Counter(
    "llm_claude_budget_skipped_total",
    "Claude jobs skipped due to budget",
    ["reason"],  # daily_cap | queue_full | budget_too_large
)
claude_throttle_wait_seconds = Histogram(
    "llm_claude_throttle_wait_seconds",
    "Time a Claude job waited for a rate-limit slot",
    buckets=[0, 1, 5, 10, 30, 60, 120],
)
claude_daily_budget_remaining = Gauge(
    "llm_claude_daily_budget_remaining",
    "Remaining Claude requests in today's cap",
)

# Prompt-cache effectiveness. Hit rate is
#   cached / (cached + uncached)  by provider.
# A flat-zero cached series on the Claude arm means the prompt prefix never
# reached the model's minimum cacheable length — the API declines silently.
prompt_tokens_cached_total = Counter(
    "llm_prompt_tokens_cached_total",
    "Input tokens served from cache (Claude cache reads; local KV prefix reuse)",
    ["provider"],
)
prompt_tokens_uncached_total = Counter(
    "llm_prompt_tokens_uncached_total",
    "Input tokens evaluated from scratch",
    ["provider"],
)
cache_write_tokens_total = Counter(
    "llm_cache_write_tokens_total",
    "Input tokens written to the prompt cache at the write premium (Claude only)",
    ["provider"],
)


def record_prompt_tokens(provider: str, cached: int, uncached: int, written: int) -> None:
    """Record one generation's prompt-cache split. Zero-valued counters are
    still initialised so a dormant cache shows as a flat 0 line, not a gap."""
    prompt_tokens_cached_total.labels(provider=provider).inc(cached)
    prompt_tokens_uncached_total.labels(provider=provider).inc(uncached)
    cache_write_tokens_total.labels(provider=provider).inc(written)
thermal_rooms_skipped_total = Counter(
    "llm_thermal_rooms_skipped_total",
    "Rooms room_thermal skipped without an LLM call because ml-analyst flagged nothing",
)
