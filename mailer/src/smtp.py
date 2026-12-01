from __future__ import annotations

from email.message import EmailMessage
from typing import Protocol

import aiosmtplib
import structlog

logger = structlog.get_logger()


class SmtpSender(Protocol):
    async def send(self, message: EmailMessage) -> None: ...


class AioSmtpSender:
    """aiosmtplib rather than smtplib in a thread executor.

    The service sends twice a day, so blocking the loop would be harmless — the
    deciding factor is cancellation: a thread holding a socket does not respond to
    task.cancel(), which fights the _shutdown() convention of cancelling everything
    on SIGTERM. aiosmtplib is pure-Python with no transitive dependencies.
    """

    def __init__(
        self,
        *,
        hostname: str,
        port: int,
        username: str,
        password: str,
        tls_mode: str,
        timeout: float,
    ) -> None:
        self._hostname = hostname
        self._port = port
        self._username = username
        self._password = password
        self._tls_mode = tls_mode
        self._timeout = timeout

    async def send(self, message: EmailMessage) -> None:
        use_tls = self._tls_mode == "implicit"
        start_tls = self._tls_mode == "starttls"
        await aiosmtplib.send(
            message,
            hostname=self._hostname,
            port=self._port,
            username=self._username or None,
            password=self._password or None,
            use_tls=use_tls,
            start_tls=start_tls or None,
            timeout=self._timeout,
        )
        logger.info("email_sent", to=message["To"], subject=message["Subject"])


class LoggingSender:
    """Dry-run sender: records what would go out without opening a socket."""

    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.sent.append(message)
        logger.info(
            "email_dry_run",
            to=message["To"],
            subject=message["Subject"],
            bytes=len(bytes(message)),
        )
