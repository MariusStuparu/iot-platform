from __future__ import annotations

from prometheus_client import Counter, Gauge

archiver_last_run_timestamp = Gauge(
    "archiver_last_run_timestamp_seconds",
    "Unix timestamp of the last successful archive run",
)
archiver_runs_total = Counter(
    "archiver_runs_total",
    "Total archive runs attempted",
)
archiver_run_errors_total = Counter(
    "archiver_run_errors_total",
    "Total failed archive runs",
)