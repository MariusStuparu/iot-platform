from __future__ import annotations

from prometheus_client import Counter, Gauge

# Set on every completed scheduler tick, including ticks where dedupe legitimately
# skipped — otherwise MailerStale would fire on the many days nothing is due.
mailer_last_run_timestamp = Gauge(
    "mailer_last_run_timestamp_seconds",
    "Unix timestamp of the last completed scheduler tick",
)
mailer_runs_total = Counter(
    "mailer_runs_total",
    "Total scheduler ticks attempted",
)
mailer_run_errors_total = Counter(
    "mailer_run_errors_total",
    "Total reports that failed to build or send",
)
mailer_emails_sent_total = Counter(
    "mailer_emails_sent_total",
    "Total emails handed to the SMTP server",
    ["report_type"],  # daily | monthly
)
mailer_reports_skipped_total = Counter(
    "mailer_reports_skipped_total",
    "Total due reports skipped because they were already claimed",
    ["report_type"],  # daily | monthly
)
