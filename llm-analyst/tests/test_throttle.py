import pytest

from src.throttle import RateLimiter, BudgetTooLarge, estimate_input_tokens


class _Clock:
    """Controllable clock + async sleep that advances it."""

    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds


def _limiter(clock, rpm=5, itpm=10_000, otpm=4_000):
    return RateLimiter(rpm=rpm, itpm=itpm, otpm=otpm, now=clock.now, sleep=clock.sleep)


def test_estimate_input_tokens_is_conservative():
    # ceil((len(system)+len(user)) / 3.5)
    assert estimate_input_tokens("a" * 7, "") == 2
    assert estimate_input_tokens("", "") == 0


async def test_rpm_blocks_sixth_call_until_window_clears():
    clock = _Clock()
    rl = _limiter(clock)
    for _ in range(5):
        e = await rl.acquire(est_input_tokens=10, reserved_output=10)
        rl.record(e, 10, 10)
    # 6th call must wait ~60s for the first entry to expire
    e = await rl.acquire(est_input_tokens=10, reserved_output=10)
    assert clock.now() >= 60.0


async def test_itpm_binds_before_rpm_for_large_prompts():
    clock = _Clock()
    rl = _limiter(clock)  # itpm 10_000
    # 3 calls of 3_500 input each = 10_500 > 10_000 -> 3rd waits
    for _ in range(2):
        e = await rl.acquire(est_input_tokens=3_500, reserved_output=10)
        rl.record(e, 3_500, 10)
    e = await rl.acquire(est_input_tokens=3_500, reserved_output=10)
    assert clock.now() >= 60.0  # had to wait for window to clear


async def test_window_eviction_allows_calls_after_60s():
    clock = _Clock()
    rl = _limiter(clock)
    for _ in range(5):
        e = await rl.acquire(est_input_tokens=10, reserved_output=10)
        rl.record(e, 10, 10)
    clock.t += 61.0  # advance past the window
    e = await rl.acquire(est_input_tokens=10, reserved_output=10)
    # no additional sleep needed beyond the manual advance
    assert clock.now() == 61.0


async def test_single_call_over_itpm_raises():
    clock = _Clock()
    rl = _limiter(clock, itpm=1_000)
    with pytest.raises(BudgetTooLarge):
        await rl.acquire(est_input_tokens=2_000, reserved_output=10)
