from __future__ import annotations

from typing import TYPE_CHECKING, TypeAlias

import asyncpg
import structlog

from .config import settings

if TYPE_CHECKING:
    from asyncpg import Connection, Record
    from asyncpg.pool import PoolConnectionProxy

    # pool.acquire() hands out a PoolConnectionProxy, which forwards to a real
    # Connection at runtime but is not a subclass of one — so annotating these
    # helpers as Connection rejects every actual caller. Accept either, which is
    # the same union asyncpg's own type stubs use internally.
    DBConnection: TypeAlias = Connection[Record] | PoolConnectionProxy[Record]

logger = structlog.get_logger()


async def connect() -> asyncpg.Connection:
    """One connection per scheduler tick, closed by the caller.

    No pool: this service opens the database twice a day.
    """
    return await asyncpg.connect(dsn=settings.postgres_dsn)


async def ensure_report_log_table(conn: DBConnection) -> None:
    """Create the send-claim table if it does not exist.

    Owned by this service rather than db/init.sql, the same way llm-analyst owns
    llm_ab_runs — it is mailer state, not platform schema.
    """
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS mailer_sent_reports (
            report_type TEXT        NOT NULL,
            period_key  TEXT        NOT NULL,
            claimed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            sent_at     TIMESTAMPTZ,
            recipients  TEXT,
            subject     TEXT,
            PRIMARY KEY (report_type, period_key)
        )
        """
    )
    logger.info("report_log_table_ready")


async def claim_report(conn: DBConnection, report_type: str, period_key: str) -> bool:
    """Claim a period before sending. False means another tick already handled it.

    Claim-before-send makes the failure mode at-most-once, which is the right
    direction for email: the archiver's catch-up re-uploads a Parquet file
    harmlessly, but a re-sent digest lands in someone's inbox twice.
    """
    row = await conn.fetchval(
        """
        INSERT INTO mailer_sent_reports (report_type, period_key)
        VALUES ($1, $2)
        ON CONFLICT (report_type, period_key) DO NOTHING
        RETURNING period_key
        """,
        report_type,
        period_key,
    )
    return row is not None


async def release_report(conn: DBConnection, report_type: str, period_key: str) -> None:
    """Undo a claim whose send failed, so the next tick can retry.

    The `sent_at IS NULL` guard is load-bearing: without it, a crash after
    mark_report_sent would delete the record of a *delivered* email and the next
    tick would send it again.
    """
    await conn.execute(
        """
        DELETE FROM mailer_sent_reports
        WHERE report_type = $1 AND period_key = $2 AND sent_at IS NULL
        """,
        report_type,
        period_key,
    )


async def mark_report_sent(
    conn: DBConnection, report_type: str, period_key: str, recipients: str, subject: str
) -> None:
    await conn.execute(
        """
        UPDATE mailer_sent_reports
        SET sent_at = now(), recipients = $3, subject = $4
        WHERE report_type = $1 AND period_key = $2
        """,
        report_type,
        period_key,
        recipients,
        subject,
    )
