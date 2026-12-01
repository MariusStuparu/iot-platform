from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import structlog

from .db import claim_report, mark_report_sent, release_report
from .message import build_message
from .render import RenderedEmail, render_daily, render_monthly
from .reports import build_daily_report, build_monthly_report, month_from_period_key
from .schedule import DAILY, MONTHLY, DueReport, daily_window, due_reports
from .smtp import SmtpSender

if TYPE_CHECKING:
    from .db import DBConnection

logger = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class RunSummary:
    sent: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


async def _render_for(
    conn: DBConnection,
    report: DueReport,
    *,
    tz: ZoneInfo,
    prefix: str,
    anomaly_limit: int,
    chart_enabled: bool,
    plug_ids: list[int] | None,
) -> RenderedEmail:
    if report.report_type == DAILY:
        start, end = daily_window(report.due_at)
        daily = await build_daily_report(conn, start, end, anomaly_limit)
        return render_daily(daily, prefix=prefix, chart_enabled=chart_enabled)

    month = month_from_period_key(report.period_key)
    monthly = await build_monthly_report(conn, month, tz, plug_ids)
    return render_monthly(monthly, prefix=prefix, chart_enabled=chart_enabled)


async def run_due_reports(
    conn: DBConnection,
    sender: SmtpSender,
    *,
    now: datetime,
    recipients: list[str],
    sender_address: str,
    tz: ZoneInfo,
    prefix: str,
    anomaly_limit: int,
    chart_enabled: bool,
    plug_ids: list[int] | None,
    daily_hour: int,
    daily_minute: int,
    monthly_hour: int,
    monthly_minute: int,
    monthly_day: int,
    max_catchup_hours: int,
) -> RunSummary:
    """Send whatever is due and not already claimed.

    One failing report never suppresses the other: each is claimed, built, sent and
    marked independently, and a failure releases only its own claim.
    """
    summary = RunSummary()
    due = due_reports(
        now,
        daily_hour=daily_hour,
        daily_minute=daily_minute,
        monthly_hour=monthly_hour,
        monthly_minute=monthly_minute,
        monthly_day=monthly_day,
        tz=tz,
        max_catchup_hours=max_catchup_hours,
    )

    for report in due:
        label = f"{report.report_type}:{report.period_key}"

        if not await claim_report(conn, report.report_type, report.period_key):
            logger.info("report_already_sent", report_type=report.report_type, period=report.period_key)
            summary.skipped.append(label)
            continue

        try:
            rendered = await _render_for(
                conn,
                report,
                tz=tz,
                prefix=prefix,
                anomaly_limit=anomaly_limit,
                chart_enabled=chart_enabled,
                plug_ids=plug_ids,
            )
            message = build_message(rendered, sender=sender_address, recipients=recipients)
            await sender.send(message)
        except Exception as exc:
            logger.error(
                "report_send_failed",
                report_type=report.report_type,
                period=report.period_key,
                error=str(exc),
            )
            await release_report(conn, report.report_type, report.period_key)
            summary.failed.append(label)
            continue

        # Past this point the mail is already out. A failure here must NOT release
        # the claim — an un-claimed delivered report would be sent a second time.
        await mark_report_sent(
            conn,
            report.report_type,
            report.period_key,
            ", ".join(recipients),
            rendered.subject,
        )
        logger.info(
            "report_sent",
            report_type=report.report_type,
            period=report.period_key,
            subject=rendered.subject,
        )
        summary.sent.append(label)

    return summary


__all__ = ["RunSummary", "run_due_reports", "DAILY", "MONTHLY"]
