from __future__ import annotations

import asyncio
import math
import time
from collections import deque

WINDOW_SECONDS = 60.0


class BudgetTooLarge(Exception):
    """A single call's input/output exceeds a per-minute limit; waiting cannot help."""


def estimate_input_tokens(system: str, user: str) -> int:
    """Conservative pre-call token estimate (avoids a count_tokens API request)."""
    return math.ceil((len(system) + len(user)) / 3.5)


class RateLimiter:
    """Enforces RPM, input-TPM and output-TPM over a rolling 60s window.

    Entries are mutable lists [ts, input_tokens, output_tokens] so a reservation
    made at acquire() time can be reconciled with actual usage via record().
    """

    def __init__(self, rpm, itpm, otpm, now=time.monotonic, sleep=asyncio.sleep) -> None:
        if rpm <= 0 or itpm <= 0 or otpm <= 0:
            raise ValueError("rpm, itpm and otpm must be positive")
        self.rpm = rpm
        self.itpm = itpm
        self.otpm = otpm
        self._now = now
        self._sleep = sleep
        self._window: deque[list[float]] = deque()

    def _evict(self, t: float) -> None:
        while self._window and (t - self._window[0][0]) >= WINDOW_SECONDS:
            self._window.popleft()

    async def acquire(self, est_input_tokens: int, reserved_output: int) -> list[float]:
        if est_input_tokens > self.itpm or reserved_output > self.otpm:
            raise BudgetTooLarge(
                f"call needs {est_input_tokens} in / {reserved_output} out; "
                f"limits are {self.itpm} / {self.otpm}"
            )
        while True:
            t = self._now()
            self._evict(t)
            reqs = len(self._window)
            in_sum = sum(e[1] for e in self._window)
            out_sum = sum(e[2] for e in self._window)
            fits = (
                reqs < self.rpm
                and in_sum + est_input_tokens <= self.itpm
                and out_sum + reserved_output <= self.otpm
            )
            if fits:
                entry = [t, float(est_input_tokens), float(reserved_output)]
                self._window.append(entry)
                return entry
            # Wait until the oldest entry expires, then re-check.
            wait = WINDOW_SECONDS - (t - self._window[0][0])
            await self._sleep(max(wait, 0.0))

    def record(self, entry: list[float], input_tokens: int, output_tokens: int) -> None:
        entry[1] = float(input_tokens)
        entry[2] = float(output_tokens)
