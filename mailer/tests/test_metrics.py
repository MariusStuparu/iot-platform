from src.metrics import (
    mailer_emails_sent_total,
    mailer_last_run_timestamp,
    mailer_reports_skipped_total,
    mailer_run_errors_total,
    mailer_runs_total,
)


def test_alert_metrics_exist_under_the_names_prometheus_rules_use():
    """k8s/prometheus-rules.yaml keys MailerStale/MailerSendFailed off exactly these."""
    mailer_last_run_timestamp.set(1.0)
    mailer_runs_total.inc()
    mailer_run_errors_total.inc()


def test_labelled_counters_accept_their_labels():
    mailer_emails_sent_total.labels("daily").inc()
    mailer_emails_sent_total.labels("monthly").inc()
    mailer_reports_skipped_total.labels("daily").inc()
    mailer_reports_skipped_total.labels("monthly").inc()
