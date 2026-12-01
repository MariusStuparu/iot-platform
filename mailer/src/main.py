from __future__ import annotations

import asyncio
import signal
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import structlog
from prometheus_client import start_http_server

from .config import settings
from .db import connect, ensure_report_log_table
from .metrics import (
    mailer_emails_sent_total,
    mailer_last_run_timestamp,
    mailer_reports_skipped_total,
    mailer_run_errors_total,
    mailer_runs_total,
)
from .runner import run_due_reports
from .schedule import _seconds_until
from .smtp import AioSmtpSender, LoggingSender, SmtpSender

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.dev.ConsoleRenderer(),
    ],
)

logger = structlog.get_logger()


def _build_sender() -> SmtpSender:
    if settings.dry_run:
        return LoggingSender()
    return AioSmtpSender(
        hostname=settings.smtp_hostname,
        port=settings.smtp_resolved_port,
        username=settings.smtp_user,
        password=settings.smtp_password,
        tls_mode=settings.smtp_tls_mode,
        timeout=float(settings.smtp_timeout_seconds),
    )


async def _tick(sender: SmtpSender, tz: ZoneInfo) -> None:
    """One scheduler pass: send whatever is due, then record that we ran."""
    mailer_runs_total.inc()
    conn = await connect()
    try:
        summary = await run_due_reports(
            conn,
            sender,
            now=datetime.now(timezone.utc),
            recipients=settings.mail_recipients,
            sender_address=settings.smtp_from,
            tz=tz,
            prefix=settings.subject_prefix,
            anomaly_limit=settings.anomaly_limit,
            chart_enabled=settings.chart_enabled,
            plug_ids=settings.plug_ids or None,
            daily_hour=settings.daily_hour,
            daily_minute=settings.daily_minute,
            monthly_hour=settings.monthly_hour,
            monthly_minute=settings.monthly_minute,
            monthly_day=settings.monthly_day,
            max_catchup_hours=settings.max_catchup_hours,
        )
    finally:
        await conn.close()

    for label in summary.sent:
        mailer_emails_sent_total.labels(label.split(":", 1)[0]).inc()
    for label in summary.skipped:
        mailer_reports_skipped_total.labels(label.split(":", 1)[0]).inc()
    if summary.failed:
        mailer_run_errors_total.inc(len(summary.failed))

    # Set even when nothing was due — otherwise MailerStale fires on every quiet day.
    mailer_last_run_timestamp.set(time.time())
    logger.info(
        "mail_tick_complete",
        sent=len(summary.sent),
        skipped=len(summary.skipped),
        failed=len(summary.failed),
    )


async def main() -> None:
    start_http_server(9100)
    logger.info("metrics_server_started", port=9100)

    tz = ZoneInfo(settings.report_timezone)
    sender = _build_sender()
    logger.info(
        "mailer_starting",
        smtp_host=settings.smtp_hostname,
        smtp_port=settings.smtp_resolved_port,
        tls_mode=settings.smtp_tls_mode,
        recipients=len(settings.mail_recipients),
        daily_local=f"{settings.daily_hour:02d}:{settings.daily_minute:02d}",
        monthly_local=f"day {settings.monthly_day} {settings.monthly_hour:02d}:{settings.monthly_minute:02d}",
        timezone=settings.report_timezone,
        dry_run=settings.dry_run,
    )

    conn = await connect()
    try:
        await ensure_report_log_table(conn)
    finally:
        await conn.close()

    # Run once on startup to catch up on a send missed while the pod was down.
    # Unlike the archiver's catch-up this is not idempotent by nature, so the claim
    # table plus MAIL_MAX_CATCHUP_HOURS are what stop it re-sending.
    try:
        await _tick(sender, tz)
    except Exception as exc:
        logger.error("initial_mail_tick_failed", error=str(exc))
        mailer_run_errors_total.inc()

    while True:
        wait = min(
            _seconds_until(settings.daily_hour, settings.daily_minute, tz=tz),
            _seconds_until(settings.monthly_hour, settings.monthly_minute, tz=tz),
        )
        logger.info("next_mail_tick_in", seconds=round(wait), hours=round(wait / 3600, 1))
        # +5s so the tick lands past the boundary rather than a hair before it.
        await asyncio.sleep(wait + 5)

        try:
            await _tick(sender, tz)
        except Exception as exc:
            logger.error("scheduled_mail_tick_failed", error=str(exc))
            mailer_run_errors_total.inc()
            # Wait a bit before retrying to avoid tight loops on persistent errors
            await asyncio.sleep(300)


def _shutdown(loop: asyncio.AbstractEventLoop) -> None:
    logger.info("mailer_shutting_down")
    for task in asyncio.all_tasks(loop):
        task.cancel()


if __name__ == "__main__":
    loop = asyncio.new_event_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _shutdown, loop)
    try:
        loop.run_until_complete(main())
    except asyncio.CancelledError:
        pass
    finally:
        loop.close()
        logger.info("mailer_stopped")
