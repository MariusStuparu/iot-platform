from src import metrics


def test_new_claude_metrics_exist():
    # provider-labelled duration
    metrics.provider_generation_seconds.labels(
        analysis_type="room_digest", provider="claude"
    ).observe(0.1)
    metrics.claude_requests_total.inc()
    metrics.claude_errors_total.inc()
    metrics.claude_budget_skipped_total.labels(reason="daily_cap").inc()
    metrics.claude_throttle_wait_seconds.observe(1.0)
    metrics.claude_daily_budget_remaining.set(42)
