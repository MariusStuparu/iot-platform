# llm-analyst A/B Test (Local vs Claude) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

> **Git note (repo owner policy):** the repo owner runs all git operations themselves. The `git commit` steps below mark logical checkpoints — the executing engineer should pause at each and let the owner commit, or skip the commit if the owner prefers.

**Goal:** Add a shadow A/B test to `llm-analyst` that runs every analysis through both the local Phi-3.5 model and the Claude API (Haiku 4.5), storing both outputs for comparison, with hard daily and per-minute usage caps and a fall-back-to-local guarantee.

**Architecture:** A `Provider` protocol fronts both backends behind the existing single `generate()` chokepoint. `run_generation()` runs local synchronously (canonical output, unchanged fact logic) and enqueues a Claude shadow job on a bounded queue. A single consumer task drains the queue, enforcing a daily request cap (counted from the A/B table) and a three-dimension rolling-window rate limiter (RPM/ITPM/OTPM), then logs the Claude output. The three daily analyses are scattered across separate hours.

**Tech Stack:** Python 3.14, asyncio, `asyncpg`, `llama-cpp-python`, `anthropic` (AsyncAnthropic), `prometheus-client`, `pydantic-settings`, `pytest` + `pytest-asyncio`, `uv` workspace.

**Spec:** `docs/superpowers/specs/2026-06-15-llm-analyst-ab-test-design.md`

---

## File Structure

| File | Responsibility |
|---|---|
| `llm-analyst/src/providers.py` | `GenResult`, `Provider` protocol, `LocalProvider`, `ClaudeProvider`, `ClaudeRefusal` |
| `llm-analyst/src/throttle.py` | `RateLimiter` (RPM/ITPM/OTPM rolling windows) + `estimate_input_tokens` |
| `llm-analyst/src/runner.py` | `run_generation`, `ClaudeJob`, the bounded queue singleton |
| `llm-analyst/src/claude_worker.py` | Single queue consumer: daily-cap + throttle + Claude call + A/B log |
| `llm-analyst/src/db.py` | `ensure_llm_ab_runs_table`, `insert_ab_run`, `count_claude_today` (additions) |
| `llm-analyst/src/config.py` | Claude + schedule settings (additions) |
| `llm-analyst/src/metrics.py` | Provider-labelled duration + Claude metrics (additions) |
| `llm-analyst/src/analysis.py` | Swap 4 `generate()` calls → `await run_generation(...)` |
| `llm-analyst/src/main.py` | Generic `_daily_loop`, scattered schedule, spawn consumer |
| `llm-analyst/src/llm.py` | Keep prompt constants + `get_model`; `generate` body moves to `LocalProvider` |
| `llm-analyst/tests/` | Unit tests + `conftest.py` |
| `llm-analyst/pyproject.toml` | Add `anthropic` dep + pytest config |
| `pyproject.toml` (root) | Add `pytest`, `pytest-asyncio` to dev group |
| `k8s/secrets.yaml(.example)`, `k8s/llm-analyst.yaml` | `ANTHROPIC_API_KEY`, `CLAUDE_ENABLED` |
| `llm-analyst/README.md` | Document A/B mode, budget, throttle, schedule |

---

### Task 1: Test + dependency scaffolding

**Files:**
- Modify: `pyproject.toml` (root, `[dependency-groups] dev`)
- Modify: `llm-analyst/pyproject.toml`
- Create: `llm-analyst/tests/conftest.py`
- Create: `llm-analyst/tests/test_smoke.py`

- [ ] **Step 1: Add dev test deps to the root pyproject**

Modify the `[dependency-groups]` block in `pyproject.toml` (root):

```toml
[dependency-groups]
dev = [
    "asyncpg-stubs",
    "uv>=0.10.9",
    "pytest>=8,<9",
    "pytest-asyncio>=0.24,<1",
]
```

- [ ] **Step 2: Add `anthropic` dep and pytest config to llm-analyst**

In `llm-analyst/pyproject.toml`, add `anthropic` to `dependencies` and append a pytest config section:

```toml
dependencies = [
    "asyncpg>=0.29,<1",
    "llama-cpp-python>=0.3,<1",
    "pydantic-settings>=2.1,<3",
    "prometheus-client>=0.20,<1",
    "structlog",
    "anthropic>=0.84,<1",
]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
```

- [ ] **Step 3: Create the test path shim**

Create `llm-analyst/tests/conftest.py`:

```python
import os
import sys

# Make `import src.<module>` work — src is the package run as `python -m src.main`.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
```

- [ ] **Step 4: Write a smoke test**

Create `llm-analyst/tests/test_smoke.py`:

```python
def test_imports_config():
    from src.config import settings
    assert settings.postgres_db == "iot_sensors"
```

- [ ] **Step 5: Sync and run**

Run: `uv sync`
Then: `uv run pytest llm-analyst/tests -v`
Expected: `test_imports_config PASSED`

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock llm-analyst/pyproject.toml llm-analyst/tests/
git commit -m "test: add pytest harness and anthropic dep to llm-analyst"
```

---

### Task 2: Config additions

**Files:**
- Modify: `llm-analyst/src/config.py`
- Test: `llm-analyst/tests/test_config.py`

- [ ] **Step 1: Write the failing test**

Create `llm-analyst/tests/test_config.py`:

```python
from src.config import settings


def test_claude_defaults_are_safe():
    assert settings.claude_enabled is False          # opt-in by default
    assert settings.claude_model == "claude-haiku-4-5"
    assert settings.claude_daily_request_cap == 50
    assert settings.claude_rpm == 5
    assert settings.claude_itpm == 10_000
    assert settings.claude_otpm == 4_000
    assert settings.claude_queue_maxsize == 64


def test_schedule_defaults_are_scattered():
    assert settings.digest_hour_utc == 4
    assert settings.thermal_hour_utc == 5
    assert settings.battery_hour_utc == 6
    assert settings.anomaly_minute_offset == 15
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest llm-analyst/tests/test_config.py -v`
Expected: FAIL with `AttributeError: 'Settings' object has no attribute 'claude_enabled'`

- [ ] **Step 3: Add the settings fields**

In `llm-analyst/src/config.py`, inside class `Settings`, after the existing `# Schedule` block add:

```python
    # Schedule (scattered so daily analyses don't overlap)
    thermal_hour_utc: int = 5
    battery_hour_utc: int = 6
    anomaly_minute_offset: int = 15  # run anomaly at :offset and :offset+30

    # Claude A/B provider
    claude_enabled: bool = bool(int(os.getenv("CLAUDE_ENABLED", "0")))
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    claude_model: str = os.getenv("CLAUDE_MODEL", "claude-haiku-4-5")
    claude_daily_request_cap: int = int(os.getenv("CLAUDE_DAILY_REQUEST_CAP", "50"))
    claude_rpm: int = int(os.getenv("CLAUDE_RPM", "5"))
    claude_itpm: int = int(os.getenv("CLAUDE_ITPM", "10000"))
    claude_otpm: int = int(os.getenv("CLAUDE_OTPM", "4000"))
    claude_queue_maxsize: int = int(os.getenv("CLAUDE_QUEUE_MAXSIZE", "64"))
```

Note: `CLAUDE_ENABLED` is parsed as `"0"`/`"1"` to match the `int()` cast; the k8s manifest sets it to `"0"`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest llm-analyst/tests/test_config.py -v`
Expected: PASS (both tests)

- [ ] **Step 5: Commit**

```bash
git add llm-analyst/src/config.py llm-analyst/tests/test_config.py
git commit -m "feat: add Claude provider and scattered-schedule config"
```

---

### Task 3: `GenResult` + `Provider` protocol + `LocalProvider`

**Files:**
- Create: `llm-analyst/src/providers.py`
- Modify: `llm-analyst/src/llm.py`
- Test: `llm-analyst/tests/test_local_provider.py`

- [ ] **Step 1: Write the failing test**

Create `llm-analyst/tests/test_local_provider.py`:

```python
import pytest

from src.providers import GenResult, LocalProvider


class _FakeLlama:
    def create_chat_completion(self, messages, max_tokens, temperature):
        assert messages[0]["role"] == "system"
        assert messages[1]["role"] == "user"
        return {
            "choices": [{"message": {"content": "  hello world  "}}],
            "usage": {"prompt_tokens": 42, "completion_tokens": 7},
        }


async def test_local_provider_returns_genresult(monkeypatch):
    monkeypatch.setattr("src.providers.get_model", lambda: _FakeLlama())
    p = LocalProvider()
    result = await p.generate("sys", "user", max_tokens=256)
    assert isinstance(result, GenResult)
    assert result.provider == "local"
    assert result.text == "hello world"        # stripped
    assert result.input_tokens == 42
    assert result.output_tokens == 7
    assert result.latency_ms >= 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest llm-analyst/tests/test_local_provider.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'src.providers'`

- [ ] **Step 3: Create `providers.py` with `GenResult`, `Provider`, `LocalProvider`**

Create `llm-analyst/src/providers.py`:

```python
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from typing import Protocol

import structlog

from .config import settings
from .llm import get_model

logger = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class GenResult:
    text: str
    provider: str          # "local" | "claude"
    model: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int


class Provider(Protocol):
    name: str
    model: str

    async def generate(self, system: str, user: str, max_tokens: int) -> GenResult: ...


class LocalProvider:
    name = "local"

    def __init__(self) -> None:
        self.model = os.path.basename(settings.model_path)

    def _call(self, system: str, user: str, max_tokens: int) -> dict:
        model = get_model()
        return model.create_chat_completion(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=max_tokens,
            temperature=0.3,
        )

    async def generate(self, system: str, user: str, max_tokens: int) -> GenResult:
        loop = asyncio.get_running_loop()
        start = time.monotonic()
        response = await loop.run_in_executor(None, self._call, system, user, max_tokens)
        latency_ms = int((time.monotonic() - start) * 1000)
        usage = response.get("usage", {})
        return GenResult(
            text=response["choices"][0]["message"]["content"].strip(),
            provider=self.name,
            model=self.model,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            latency_ms=latency_ms,
        )
```

- [ ] **Step 4: Reduce `llm.py::generate` to delegate (keep backward-compatible shim)**

In `llm-analyst/src/llm.py`, replace the body of `generate` so the blocking call lives in one place. Replace lines 28-38 (the `generate` function) with:

```python
def generate(system_prompt: str, user_prompt: str, max_tokens: int | None = None) -> str:
    model = get_model()
    response = model.create_chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=max_tokens if max_tokens is not None else settings.model_max_tokens,
        temperature=0.3,
    )
    return response["choices"][0]["message"]["content"].strip()
```

(No functional change — this stays as a shim for any caller not yet migrated; `LocalProvider` is the new path. Leave the `*_SYSTEM_PROMPT` constants untouched.)

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest llm-analyst/tests/test_local_provider.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add llm-analyst/src/providers.py llm-analyst/src/llm.py llm-analyst/tests/test_local_provider.py
git commit -m "feat: add Provider protocol and LocalProvider"
```

---

### Task 4: `ClaudeProvider`

**Files:**
- Modify: `llm-analyst/src/providers.py`
- Test: `llm-analyst/tests/test_claude_provider.py`

- [ ] **Step 1: Write the failing test**

Create `llm-analyst/tests/test_claude_provider.py`:

```python
import pytest

from src.providers import ClaudeProvider, ClaudeRefusal, GenResult


class _Block:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _Usage:
    input_tokens = 100
    output_tokens = 20


class _Resp:
    def __init__(self, stop_reason="end_turn", text="claude says hi"):
        self.stop_reason = stop_reason
        self.content = [_Block(text)]
        self.usage = _Usage()


class _FakeMessages:
    def __init__(self, resp):
        self._resp = resp
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._resp


class _FakeClient:
    def __init__(self, resp):
        self.messages = _FakeMessages(resp)


async def test_claude_provider_maps_response():
    client = _FakeClient(_Resp())
    p = ClaudeProvider(client=client, model="claude-haiku-4-5")
    result = await p.generate("sys", "user", max_tokens=256)
    assert isinstance(result, GenResult)
    assert result.provider == "claude"
    assert result.model == "claude-haiku-4-5"
    assert result.text == "claude says hi"
    assert result.input_tokens == 100
    assert result.output_tokens == 20
    # request shape: system separate, single user message
    sent = client.messages.calls[0]
    assert sent["model"] == "claude-haiku-4-5"
    assert sent["max_tokens"] == 256
    assert sent["system"] == "sys"
    assert sent["messages"] == [{"role": "user", "content": "user"}]


async def test_claude_provider_raises_on_refusal():
    client = _FakeClient(_Resp(stop_reason="refusal", text=""))
    p = ClaudeProvider(client=client, model="claude-haiku-4-5")
    with pytest.raises(ClaudeRefusal):
        await p.generate("sys", "user", max_tokens=256)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest llm-analyst/tests/test_claude_provider.py -v`
Expected: FAIL with `ImportError: cannot import name 'ClaudeProvider'`

- [ ] **Step 3: Add `ClaudeProvider` and `ClaudeRefusal` to `providers.py`**

Append to `llm-analyst/src/providers.py`:

```python
class ClaudeRefusal(Exception):
    """Claude declined the request (stop_reason == 'refusal')."""


class ClaudeProvider:
    name = "claude"

    def __init__(self, client=None, model: str | None = None) -> None:
        self.model = model or settings.claude_model
        if client is None:
            from anthropic import AsyncAnthropic

            client = AsyncAnthropic(api_key=settings.anthropic_api_key)
        self._client = client

    async def generate(self, system: str, user: str, max_tokens: int) -> GenResult:
        start = time.monotonic()
        response = await self._client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        latency_ms = int((time.monotonic() - start) * 1000)

        if getattr(response, "stop_reason", None) == "refusal":
            raise ClaudeRefusal(self.model)

        text = "".join(
            b.text for b in response.content if getattr(b, "type", None) == "text"
        ).strip()
        usage = response.usage
        return GenResult(
            text=text,
            provider=self.name,
            model=self.model,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            latency_ms=latency_ms,
        )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest llm-analyst/tests/test_claude_provider.py -v`
Expected: PASS (both tests)

- [ ] **Step 5: Commit**

```bash
git add llm-analyst/src/providers.py llm-analyst/tests/test_claude_provider.py
git commit -m "feat: add ClaudeProvider with refusal handling"
```

---

### Task 5: `RateLimiter` + `estimate_input_tokens`

**Files:**
- Create: `llm-analyst/src/throttle.py`
- Test: `llm-analyst/tests/test_throttle.py`

- [ ] **Step 1: Write the failing tests**

Create `llm-analyst/tests/test_throttle.py`:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest llm-analyst/tests/test_throttle.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'src.throttle'`

- [ ] **Step 3: Implement `throttle.py`**

Create `llm-analyst/src/throttle.py`:

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest llm-analyst/tests/test_throttle.py -v`
Expected: PASS (all 5 tests)

- [ ] **Step 5: Commit**

```bash
git add llm-analyst/src/throttle.py llm-analyst/tests/test_throttle.py
git commit -m "feat: add RateLimiter and input-token estimator"
```

---

### Task 6: DB helpers (`ensure_llm_ab_runs_table`, `insert_ab_run`, `count_claude_today`)

**Files:**
- Modify: `llm-analyst/src/db.py`
- Test: `llm-analyst/tests/test_db_ab.py`

- [ ] **Step 1: Write the failing test**

Create `llm-analyst/tests/test_db_ab.py`:

```python
import uuid

from src.db import count_claude_today, ensure_llm_ab_runs_table, insert_ab_run


class _FakeConn:
    def __init__(self, fetchval_result=0):
        self.executed = []
        self._fetchval_result = fetchval_result
        self.fetchval_args = None

    async def execute(self, sql, *args):
        self.executed.append((sql, args))

    async def fetchval(self, sql, *args):
        self.fetchval_args = (sql, args)
        return self._fetchval_result


async def test_ensure_table_creates_table_and_indexes():
    conn = _FakeConn()
    await ensure_llm_ab_runs_table(conn)
    joined = " ".join(sql for sql, _ in conn.executed)
    assert "CREATE TABLE IF NOT EXISTS llm_ab_runs" in joined
    assert "idx_llm_ab_runs_provider_ts" in joined
    assert "idx_llm_ab_runs_run_id" in joined


async def test_insert_ab_run_passes_all_columns():
    conn = _FakeConn()
    rid = uuid.uuid4()
    await insert_ab_run(
        conn,
        run_id=rid,
        analysis_type="room_digest",
        provider="local",
        model="phi-3.5",
        room_name="Bucatarie",
        output="hi",
        is_no_insight=False,
        input_tokens=10,
        output_tokens=5,
        latency_ms=123,
    )
    sql, args = conn.executed[0]
    assert "INSERT INTO llm_ab_runs" in sql
    assert args == (rid, "room_digest", "local", "phi-3.5", "Bucatarie",
                    "hi", False, 10, 5, 123)


async def test_count_claude_today_returns_fetchval():
    conn = _FakeConn(fetchval_result=7)
    n = await count_claude_today(conn)
    assert n == 7
    sql, _ = conn.fetchval_args
    assert "provider = 'claude'" in sql
    assert "date_trunc('day'" in sql
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest llm-analyst/tests/test_db_ab.py -v`
Expected: FAIL with `ImportError: cannot import name 'ensure_llm_ab_runs_table'`

- [ ] **Step 3: Add the three helpers to `db.py`**

Append to `llm-analyst/src/db.py` (after `insert_fact`):

```python
async def ensure_llm_ab_runs_table(conn: asyncpg.Connection) -> None:
    """Idempotently create the A/B comparison table (owned solely by llm-analyst)."""
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS llm_ab_runs (
            id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            ts            TIMESTAMPTZ NOT NULL DEFAULT now(),
            run_id        UUID        NOT NULL,
            analysis_type TEXT        NOT NULL,
            provider      TEXT        NOT NULL,
            model         TEXT        NOT NULL,
            room_name     TEXT,
            output        TEXT        NOT NULL,
            is_no_insight BOOLEAN     NOT NULL,
            input_tokens  INT,
            output_tokens INT,
            latency_ms    INT
        )
        """
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_llm_ab_runs_provider_ts "
        "ON llm_ab_runs (provider, ts)"
    )
    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_llm_ab_runs_run_id ON llm_ab_runs (run_id)"
    )


async def insert_ab_run(
    conn: asyncpg.Connection,
    *,
    run_id,
    analysis_type: str,
    provider: str,
    model: str,
    room_name: str | None,
    output: str,
    is_no_insight: bool,
    input_tokens: int | None,
    output_tokens: int | None,
    latency_ms: int,
) -> None:
    await conn.execute(
        """
        INSERT INTO llm_ab_runs
            (run_id, analysis_type, provider, model, room_name,
             output, is_no_insight, input_tokens, output_tokens, latency_ms)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
        """,
        run_id,
        analysis_type,
        provider,
        model,
        room_name,
        output,
        is_no_insight,
        input_tokens,
        output_tokens,
        latency_ms,
    )


async def count_claude_today(conn: asyncpg.Connection) -> int:
    return await conn.fetchval(
        """
        SELECT count(*) FROM llm_ab_runs
        WHERE provider = 'claude'
          AND ts >= date_trunc('day', now() AT TIME ZONE 'utc')
        """
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest llm-analyst/tests/test_db_ab.py -v`
Expected: PASS (all 3 tests)

- [ ] **Step 5: Commit**

```bash
git add llm-analyst/src/db.py llm-analyst/tests/test_db_ab.py
git commit -m "feat: add llm_ab_runs table helpers and daily Claude count"
```

---

### Task 7: Metrics additions

**Files:**
- Modify: `llm-analyst/src/metrics.py`
- Test: `llm-analyst/tests/test_metrics.py`

- [ ] **Step 1: Write the failing test**

Create `llm-analyst/tests/test_metrics.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest llm-analyst/tests/test_metrics.py -v`
Expected: FAIL with `AttributeError: module 'src.metrics' has no attribute 'provider_generation_seconds'`

- [ ] **Step 3: Add the metrics**

Append to `llm-analyst/src/metrics.py`:

```python
from prometheus_client import Gauge

provider_generation_seconds = Histogram(
    "llm_provider_generation_seconds",
    "Generation wall time per analysis type and provider",
    ["analysis_type", "provider"],  # provider: local | claude
    buckets=[0.5, 1, 2, 5, 10, 30, 60, 120, 300],
)
claude_requests_total = Counter(
    "llm_claude_requests_total",
    "Successful Claude API generations",
)
claude_errors_total = Counter(
    "llm_claude_errors_total",
    "Claude API calls that errored or were refused",
)
claude_budget_skipped_total = Counter(
    "llm_claude_budget_skipped_total",
    "Claude jobs skipped due to budget",
    ["reason"],  # daily_cap | queue_full
)
claude_throttle_wait_seconds = Histogram(
    "llm_claude_throttle_wait_seconds",
    "Time a Claude job waited for a rate-limit slot",
    buckets=[0, 1, 5, 10, 30, 60, 120],
)
claude_daily_budget_remaining = Gauge(
    "llm_claude_daily_budget_remaining",
    "Remaining Claude requests in today's cap",
)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest llm-analyst/tests/test_metrics.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add llm-analyst/src/metrics.py llm-analyst/tests/test_metrics.py
git commit -m "feat: add provider-labelled and Claude budget metrics"
```

---

### Task 8: `run_generation` + queue (`runner.py`)

**Files:**
- Create: `llm-analyst/src/runner.py`
- Test: `llm-analyst/tests/test_runner.py`

- [ ] **Step 1: Write the failing test**

Create `llm-analyst/tests/test_runner.py`:

```python
import asyncio

import pytest

import src.runner as runner
from src.providers import GenResult


class _FakeConn:
    def __init__(self):
        self.rows = []

    async def execute(self, sql, *args):
        self.rows.append((sql, args))


class _FakeLocal:
    name = "local"
    model = "phi-3.5"

    def __init__(self, text):
        self._text = text

    async def generate(self, system, user, max_tokens):
        return GenResult(self._text, "local", "phi-3.5", 10, 5, 12)


@pytest.fixture(autouse=True)
def _reset_queue(monkeypatch):
    runner._queue = None
    yield
    runner._queue = None


async def test_run_generation_returns_local_text_and_logs(monkeypatch):
    monkeypatch.setattr(settings_attr := runner.settings, "claude_enabled", False)
    monkeypatch.setattr(runner, "_local", _FakeLocal("the digest"))
    conn = _FakeConn()
    text = await runner.run_generation(
        conn, analysis_type="room_digest", system="s", user="u",
        max_tokens=256, room_name="Bucatarie",
    )
    assert text == "the digest"
    # local A/B row written
    assert any("INSERT INTO llm_ab_runs" in sql for sql, _ in conn.rows)
    # nothing enqueued when disabled
    assert runner._queue is None


async def test_run_generation_enqueues_when_enabled(monkeypatch):
    monkeypatch.setattr(runner.settings, "claude_enabled", True)
    monkeypatch.setattr(runner.settings, "claude_queue_maxsize", 8)
    monkeypatch.setattr(runner, "_local", _FakeLocal("NO_INSIGHT"))
    conn = _FakeConn()
    await runner.run_generation(
        conn, analysis_type="anomaly_check", system="s", user="u", max_tokens=256,
    )
    q = runner.get_queue()
    assert q.qsize() == 1
    job = q.get_nowait()
    assert job.analysis_type == "anomaly_check"
    assert job.system == "s"


async def test_run_generation_drops_on_full_queue(monkeypatch):
    monkeypatch.setattr(runner.settings, "claude_enabled", True)
    monkeypatch.setattr(runner.settings, "claude_queue_maxsize", 1)
    monkeypatch.setattr(runner, "_local", _FakeLocal("x"))
    skipped = []
    monkeypatch.setattr(
        runner.metrics.claude_budget_skipped_total, "labels",
        lambda reason: type("C", (), {"inc": lambda self: skipped.append(reason)})(),
    )
    conn = _FakeConn()
    # fill the queue (maxsize 1) then overflow
    await runner.run_generation(conn, analysis_type="a", system="s", user="u", max_tokens=1)
    await runner.run_generation(conn, analysis_type="a", system="s", user="u", max_tokens=1)
    assert "queue_full" in skipped
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest llm-analyst/tests/test_runner.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'src.runner'`

- [ ] **Step 3: Implement `runner.py`**

Create `llm-analyst/src/runner.py`:

```python
from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass

import asyncpg
import structlog

from . import metrics
from .config import settings
from .db import insert_ab_run
from .providers import LocalProvider

logger = structlog.get_logger()

_NO_INSIGHT = re.compile(r"^NO_INSIGHT\b")

_local = LocalProvider()
_queue: asyncio.Queue | None = None


@dataclass(frozen=True, slots=True)
class ClaudeJob:
    run_id: uuid.UUID
    analysis_type: str
    room_name: str | None
    system: str
    user: str
    max_tokens: int


def get_queue() -> asyncio.Queue:
    global _queue
    if _queue is None:
        _queue = asyncio.Queue(maxsize=settings.claude_queue_maxsize)
    return _queue


async def run_generation(
    conn: asyncpg.Connection,
    *,
    analysis_type: str,
    system: str,
    user: str,
    max_tokens: int,
    room_name: str | None = None,
) -> str:
    """Run the local provider (canonical), log it, optionally enqueue a Claude shadow."""
    run_id = uuid.uuid4()
    local = await _local.generate(system, user, max_tokens)
    is_no_insight = bool(_NO_INSIGHT.match(local.text.upper()))

    metrics.provider_generation_seconds.labels(
        analysis_type=analysis_type, provider="local"
    ).observe(local.latency_ms / 1000)

    await insert_ab_run(
        conn,
        run_id=run_id,
        analysis_type=analysis_type,
        provider="local",
        model=local.model,
        room_name=room_name,
        output=local.text,
        is_no_insight=is_no_insight,
        input_tokens=local.input_tokens,
        output_tokens=local.output_tokens,
        latency_ms=local.latency_ms,
    )

    if settings.claude_enabled:
        job = ClaudeJob(
            run_id=run_id,
            analysis_type=analysis_type,
            room_name=room_name,
            system=system,
            user=user,
            max_tokens=max_tokens,
        )
        try:
            get_queue().put_nowait(job)
        except asyncio.QueueFull:
            metrics.claude_budget_skipped_total.labels(reason="queue_full").inc()
            logger.warning("claude_job_dropped", reason="queue_full", run_id=str(run_id))

    return local.text
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest llm-analyst/tests/test_runner.py -v`
Expected: PASS (all 3 tests)

- [ ] **Step 5: Commit**

```bash
git add llm-analyst/src/runner.py llm-analyst/tests/test_runner.py
git commit -m "feat: add run_generation dual-run orchestrator and Claude queue"
```

---

### Task 9: Claude consumer (`claude_worker.py`)

**Files:**
- Create: `llm-analyst/src/claude_worker.py`
- Test: `llm-analyst/tests/test_claude_worker.py`

- [ ] **Step 1: Write the failing test**

Create `llm-analyst/tests/test_claude_worker.py`:

```python
import uuid

import pytest

import src.claude_worker as worker
from src.providers import ClaudeRefusal, GenResult
from src.runner import ClaudeJob
from src.throttle import RateLimiter


class _FakeConn:
    def __init__(self, count_today=0):
        self.rows = []
        self._count = count_today

    async def execute(self, sql, *args):
        self.rows.append((sql, args))

    async def fetchval(self, sql, *args):
        return self._count


class _FakeClaude:
    name = "claude"
    model = "claude-haiku-4-5"

    def __init__(self, result=None, exc=None):
        self._result = result
        self._exc = exc
        self.calls = 0

    async def generate(self, system, user, max_tokens):
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return self._result


def _job():
    return ClaudeJob(uuid.uuid4(), "room_digest", "Bucatarie", "sys", "user", 256)


def _limiter():
    # near-instant clock so acquire never really waits
    return RateLimiter(rpm=5, itpm=10_000, otpm=4_000,
                       now=lambda: 0.0, sleep=lambda s: _noop())


async def _noop():
    return None


async def test_process_job_inserts_claude_row(monkeypatch):
    conn = _FakeConn(count_today=0)
    monkeypatch.setattr(worker.settings, "claude_daily_request_cap", 50)
    claude = _FakeClaude(result=GenResult("claude text", "claude", "claude-haiku-4-5", 100, 20, 30))
    await worker.process_job(_job(), conn, _limiter(), claude)
    assert claude.calls == 1
    assert any("INSERT INTO llm_ab_runs" in sql for sql, _ in conn.rows)


async def test_process_job_skips_when_cap_reached(monkeypatch):
    conn = _FakeConn(count_today=50)
    monkeypatch.setattr(worker.settings, "claude_daily_request_cap", 50)
    claude = _FakeClaude(result=GenResult("x", "claude", "m", 1, 1, 1))
    skipped = []
    monkeypatch.setattr(
        worker.metrics.claude_budget_skipped_total, "labels",
        lambda reason: type("C", (), {"inc": lambda self: skipped.append(reason)})(),
    )
    await worker.process_job(_job(), conn, _limiter(), claude)
    assert claude.calls == 0
    assert "daily_cap" in skipped


async def test_process_job_swallows_errors(monkeypatch):
    conn = _FakeConn(count_today=0)
    monkeypatch.setattr(worker.settings, "claude_daily_request_cap", 50)
    claude = _FakeClaude(exc=ClaudeRefusal("refused"))
    errors = []
    monkeypatch.setattr(worker.metrics.claude_errors_total, "inc", lambda: errors.append(1))
    # must NOT raise
    await worker.process_job(_job(), conn, _limiter(), claude)
    assert errors == [1]
    # no claude row written on failure
    assert not any("INSERT INTO llm_ab_runs" in sql for sql, _ in conn.rows)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest llm-analyst/tests/test_claude_worker.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'src.claude_worker'`

- [ ] **Step 3: Implement `claude_worker.py`**

Create `llm-analyst/src/claude_worker.py`:

```python
from __future__ import annotations

import re
import time

import asyncpg
import structlog

from . import metrics
from .config import settings
from .db import count_claude_today, insert_ab_run
from .providers import ClaudeProvider
from .runner import ClaudeJob, get_queue
from .throttle import BudgetTooLarge, RateLimiter, estimate_input_tokens

logger = structlog.get_logger()

_NO_INSIGHT = re.compile(r"^NO_INSIGHT\b")


async def process_job(
    job: ClaudeJob,
    conn: asyncpg.Connection,
    limiter: RateLimiter,
    provider: ClaudeProvider,
) -> None:
    """Process one Claude shadow job. Never raises — failures are logged + counted."""
    used = await count_claude_today(conn)
    remaining = settings.claude_daily_request_cap - used
    metrics.claude_daily_budget_remaining.set(max(remaining, 0))
    if remaining <= 0:
        metrics.claude_budget_skipped_total.labels(reason="daily_cap").inc()
        logger.info("claude_job_skipped", reason="daily_cap", used=used)
        return

    est_in = estimate_input_tokens(job.system, job.user)
    _wait_start = time.monotonic()
    try:
        entry = await limiter.acquire(est_input_tokens=est_in, reserved_output=job.max_tokens)
    except BudgetTooLarge as exc:
        metrics.claude_errors_total.inc()
        logger.warning("claude_job_too_large", run_id=str(job.run_id), error=str(exc))
        return
    metrics.claude_throttle_wait_seconds.observe(time.monotonic() - _wait_start)

    try:
        result = await provider.generate(job.system, job.user, job.max_tokens)
    except Exception as exc:  # ClaudeRefusal, API errors, network — never propagate
        # Keep the reservation as the conservative estimate; the request may have
        # consumed quota even on failure.
        limiter.record(entry, est_in, job.max_tokens)
        metrics.claude_errors_total.inc()
        logger.warning("claude_job_failed", run_id=str(job.run_id), error=repr(exc))
        return

    limiter.record(entry, result.input_tokens or est_in, result.output_tokens or 0)
    metrics.claude_requests_total.inc()
    metrics.provider_generation_seconds.labels(
        analysis_type=job.analysis_type, provider="claude"
    ).observe(result.latency_ms / 1000)

    await insert_ab_run(
        conn,
        run_id=job.run_id,
        analysis_type=job.analysis_type,
        provider="claude",
        model=result.model,
        room_name=job.room_name,
        output=result.text,
        is_no_insight=bool(_NO_INSIGHT.match(result.text.upper())),
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=result.latency_ms,
    )
    logger.info("claude_job_complete", run_id=str(job.run_id), analysis_type=job.analysis_type)


async def claude_consumer(pool: asyncpg.Pool) -> None:
    """Single consumer: drains the queue sequentially so rate limiting is race-free."""
    limiter = RateLimiter(rpm=settings.claude_rpm, itpm=settings.claude_itpm, otpm=settings.claude_otpm)
    provider = ClaudeProvider()
    queue = get_queue()
    logger.info("claude_consumer_started", rpm=settings.claude_rpm,
                itpm=settings.claude_itpm, otpm=settings.claude_otpm)
    while True:
        job = await queue.get()
        try:
            async with pool.acquire() as conn:
                await process_job(job, conn, limiter, provider)
        except Exception as exc:
            logger.error("claude_consumer_error", error=repr(exc))
        finally:
            queue.task_done()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest llm-analyst/tests/test_claude_worker.py -v`
Expected: PASS (all 3 tests)

- [ ] **Step 5: Commit**

```bash
git add llm-analyst/src/claude_worker.py llm-analyst/tests/test_claude_worker.py
git commit -m "feat: add single Claude consumer with daily cap and throttle"
```

---

### Task 10: Scattered scheduling helper

**Files:**
- Modify: `llm-analyst/src/main.py`
- Test: `llm-analyst/tests/test_schedule.py`

- [ ] **Step 1: Write the failing test**

Create `llm-analyst/tests/test_schedule.py`:

```python
from datetime import datetime, timezone

from src.main import _seconds_until


def test_seconds_until_same_day_future_hour():
    now = datetime(2026, 6, 15, 3, 0, 0, tzinfo=timezone.utc)
    # next 04:00 is 1 hour away
    assert _seconds_until(4, 0, now=now) == 3600.0


def test_seconds_until_wraps_to_next_day():
    now = datetime(2026, 6, 15, 5, 30, 0, tzinfo=timezone.utc)
    # 04:00 already passed -> next day 04:00 = 22.5 hours
    assert _seconds_until(4, 0, now=now) == 22.5 * 3600


def test_seconds_until_respects_minute():
    now = datetime(2026, 6, 15, 4, 0, 0, tzinfo=timezone.utc)
    # next 04:15 is 15 minutes away
    assert _seconds_until(4, 15, now=now) == 900.0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest llm-analyst/tests/test_schedule.py -v`
Expected: FAIL with `ImportError: cannot import name '_seconds_until'`

- [ ] **Step 3: Add the pure schedule helper to `main.py`**

In `llm-analyst/src/main.py`, add this function (and keep `_seconds_until_next_digest` for now; it will be removed in Task 11):

```python
def _seconds_until(hour: int, minute: int = 0, now: datetime | None = None) -> float:
    now = now or datetime.now(timezone.utc)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest llm-analyst/tests/test_schedule.py -v`
Expected: PASS (all 3 tests)

- [ ] **Step 5: Commit**

```bash
git add llm-analyst/src/main.py llm-analyst/tests/test_schedule.py
git commit -m "feat: add minute-aware schedule helper"
```

---

### Task 11: Wire scattered loops + Claude consumer into `main.py`

**Files:**
- Modify: `llm-analyst/src/main.py`

- [ ] **Step 1: Replace the combined digest loop with scattered per-analysis loops**

In `llm-analyst/src/main.py`, delete `_seconds_until_next_digest`, `_digest_loop`, and `_anomaly_loop`, and replace them with:

```python
async def _daily_loop(hour: int, name: str, runner_coro) -> None:
    """Run a single analysis once per day at the given UTC hour."""
    while True:
        wait = _seconds_until(hour)
        logger.info("next_run_in", analysis=name, seconds=round(wait), hours=round(wait / 3600, 1))
        await asyncio.sleep(wait)
        pool = await get_pool()
        async with pool.acquire() as conn:
            try:
                await runner_coro(conn)
            except Exception as exc:
                logger.error("daily_analysis_failed", analysis=name, error=str(exc))


async def _anomaly_loop() -> None:
    """Run anomaly checks every `anomaly_interval_minutes`, aligned to a minute offset."""
    interval = settings.anomaly_interval_minutes * 60
    # Align first run to the next :offset / :offset+30 so it never coincides with the dailies.
    now = datetime.now(timezone.utc)
    offsets = sorted({settings.anomaly_minute_offset % 60,
                      (settings.anomaly_minute_offset + 30) % 60})
    waits = []
    for off in offsets:
        target = now.replace(minute=off, second=0, microsecond=0)
        if target <= now:
            target += timedelta(hours=1)
        waits.append((target - now).total_seconds())
    await asyncio.sleep(min(waits))

    while True:
        pool = await get_pool()
        async with pool.acquire() as conn:
            try:
                await run_anomaly_check(conn)
            except Exception as exc:
                logger.error("anomaly_check_failed", error=str(exc))
        await asyncio.sleep(interval)
```

- [ ] **Step 2: Update imports and the `main()` TaskGroup**

At the top of `main.py`, ensure these imports exist:

```python
from .analysis import run_anomaly_check, run_battery_analysis, run_room_digests, run_room_thermal
from .claude_worker import claude_consumer
from .db import close_pool, ensure_llm_ab_runs_table, get_pool
```

Replace the body of `main()` from the `start_http_server` line through the `TaskGroup` block with:

```python
    start_http_server(9100)
    logger.info("metrics_server_started", port=9100)

    # Pre-load the model at startup so we fail fast if the file is missing
    from .llm import get_model
    get_model()

    pool = await get_pool()
    async with pool.acquire() as conn:
        # Idempotently ensure the A/B table exists (owned solely by llm-analyst)
        await ensure_llm_ab_runs_table(conn)
        # Run initial digest on startup to catch up
        try:
            await run_room_digests(conn)
        except Exception as exc:
            logger.error("initial_room_digests_failed", error=str(exc))

    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(_daily_loop(settings.digest_hour_utc, "room_digest", run_room_digests))
            tg.create_task(_daily_loop(settings.thermal_hour_utc, "room_thermal", run_room_thermal))
            tg.create_task(_daily_loop(settings.battery_hour_utc, "battery", run_battery_analysis))
            tg.create_task(_anomaly_loop())
            if settings.claude_enabled:
                tg.create_task(claude_consumer(pool))
    except* Exception as eg:
        for exc in eg.exceptions:
            logger.error("loop_failed", error=str(exc))
```

Also update the startup log line in `main()` to include the new schedule fields:

```python
    logger.info(
        "llm_analyst_starting",
        digest_hour_utc=settings.digest_hour_utc,
        thermal_hour_utc=settings.thermal_hour_utc,
        battery_hour_utc=settings.battery_hour_utc,
        anomaly_interval_minutes=settings.anomaly_interval_minutes,
        claude_enabled=settings.claude_enabled,
        model_path=settings.model_path,
    )
```

- [ ] **Step 2.5: Re-run the schedule test (guards against import breakage)**

Run: `uv run pytest llm-analyst/tests/test_schedule.py -v`
Expected: PASS (the `_seconds_until` import still resolves after the edits)

- [ ] **Step 3: Verify the whole module imports and the full suite passes**

Run: `uv run python -c "import sys; sys.path.insert(0,'llm-analyst'); import src.main; print('ok')"`
Expected: prints `ok` (no ImportError)

Run: `uv run pytest llm-analyst/tests -v`
Expected: all tests PASS

- [ ] **Step 4: Commit**

```bash
git add llm-analyst/src/main.py
git commit -m "feat: scatter daily analyses across hours and spawn Claude consumer"
```

---

### Task 12: Migrate `analysis.py` call sites to `run_generation`

**Files:**
- Modify: `llm-analyst/src/analysis.py`
- Test: `llm-analyst/tests/test_analysis_wiring.py`

- [ ] **Step 1: Write the failing test (anomaly path, fully faked)**

Create `llm-analyst/tests/test_analysis_wiring.py`:

```python
import src.analysis as analysis
from src.db import RecentFact
from datetime import datetime, timezone


class _FakeConn:
    async def fetch(self, *a, **k):
        return []
    async def execute(self, *a, **k):
        return None


async def test_anomaly_uses_run_generation(monkeypatch):
    captured = {}

    async def fake_run_generation(conn, *, analysis_type, system, user, max_tokens, room_name=None):
        captured["analysis_type"] = analysis_type
        captured["room_name"] = room_name
        return "NO_INSIGHT"  # so it short-circuits without insert_fact

    monkeypatch.setattr(analysis, "run_generation", fake_run_generation)
    monkeypatch.setattr(
        analysis, "fetch_recent_facts",
        lambda *a, **k: _coro([RecentFact("motion", "x", datetime.now(timezone.utc))]),
    )
    monkeypatch.setattr(analysis, "fetch_room_temperatures", lambda *a, **k: _coro([]))
    monkeypatch.setattr(analysis, "fetch_exterior_readings", lambda *a, **k: _coro([]))

    await analysis.run_anomaly_check(_FakeConn())
    assert captured["analysis_type"] == "anomaly_check"


async def _coro(value):
    return value
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest llm-analyst/tests/test_analysis_wiring.py -v`
Expected: FAIL — `run_generation` is not yet imported in `analysis.py` (`AttributeError`)

- [ ] **Step 3: Replace the `generate` import and the four call sites**

In `llm-analyst/src/analysis.py`:

(a) Change the import block (lines 22-28) from importing `generate` to importing `run_generation`:

```python
from .llm import (
    ANOMALY_SYSTEM_PROMPT,
    BATTERY_SYSTEM_PROMPT,
    DIGEST_SYSTEM_PROMPT,
    THERMAL_SYSTEM_PROMPT,
)
from .runner import run_generation
```

(b) **room_digest** — replace the metrics/`generate` block (currently lines ~127-133) with:

```python
        metrics.analysis_runs_total.labels(analysis_type="room_digest").inc()
        logger.info("room_digest_prompting", room=room_name, prompt_length=len(user_prompt))
        digest = await run_generation(
            conn,
            analysis_type="room_digest",
            system=DIGEST_SYSTEM_PROMPT,
            user=user_prompt,
            max_tokens=256,
            room_name=room_name,
        )
```

(c) **anomaly_check** — replace the metrics/`generate` block (currently lines ~161-165) with:

```python
    metrics.analysis_runs_total.labels(analysis_type="anomaly_check").inc()
    logger.info("anomaly_check_prompting", fact_count=len(facts))
    insight = await run_generation(
        conn,
        analysis_type="anomaly_check",
        system=ANOMALY_SYSTEM_PROMPT,
        user=user_prompt,
        max_tokens=settings.model_max_tokens,
    )
```

(d) **battery** — replace the metrics/`generate` block (currently lines ~211-215) with:

```python
    metrics.analysis_runs_total.labels(analysis_type="battery").inc()
    logger.info("battery_analysis_prompting", device_count=len(batteries))
    insight = await run_generation(
        conn,
        analysis_type="battery",
        system=BATTERY_SYSTEM_PROMPT,
        user=user_prompt,
        max_tokens=settings.model_max_tokens,
    )
```

(e) **room_thermal** — replace the metrics/`generate` block (currently lines ~267-273) with:

```python
        metrics.analysis_runs_total.labels(analysis_type="room_thermal").inc()
        logger.info("room_thermal_prompting", room=room_name)
        analysis = await run_generation(
            conn,
            analysis_type="room_thermal",
            system=THERMAL_SYSTEM_PROMPT,
            user=user_prompt,
            max_tokens=256,
            room_name=room_name,
        )
```

(f) Remove the now-unused `import time` at the top of `analysis.py` if nothing else uses it (the `time.monotonic()` / `generation_duration_seconds.observe(...)` lines are gone). The `generation_duration_seconds` metric is no longer referenced here — duration is recorded inside `run_generation` via `provider_generation_seconds`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest llm-analyst/tests/test_analysis_wiring.py -v`
Expected: PASS

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest llm-analyst/tests -v`
Expected: all tests PASS

- [ ] **Step 6: Commit**

```bash
git add llm-analyst/src/analysis.py llm-analyst/tests/test_analysis_wiring.py
git commit -m "refactor: route analysis through run_generation dual-run"
```

---

### Task 13: Deployment wiring (secrets, manifest, README)

**Files:**
- Modify: `k8s/secrets.yaml`, `k8s/secrets.yaml.example`
- Modify: `k8s/llm-analyst.yaml`
- Modify: `llm-analyst/README.md`

- [ ] **Step 1: Add the API key to secrets**

In `k8s/secrets.yaml.example`, add under the secret's `stringData:` (match existing indentation/format):

```yaml
  ANTHROPIC_API_KEY: "sk-ant-xxxxxxxx-replace-me"
```

Mirror the same key into `k8s/secrets.yaml` with the real value (the owner fills the real key).

- [ ] **Step 2: Wire env into the llm-analyst Deployment**

In `k8s/llm-analyst.yaml`, in the `llm-analyst` container `env:` list, add:

```yaml
            - name: CLAUDE_ENABLED
              value: "0"            # opt-in: set to "1" to start the Claude A/B arm
            - name: CLAUDE_MODEL
              value: "claude-haiku-4-5"
            - name: CLAUDE_DAILY_REQUEST_CAP
              value: "50"
            - name: ANTHROPIC_API_KEY
              valueFrom:
                secretKeyRef:
                  name: iot-secrets        # match the existing secret name in this file
                  key: ANTHROPIC_API_KEY
```

Verify `name: iot-secrets` matches the `secretKeyRef.name` already used by other env entries in this file; if the secret is named differently, use that name.

- [ ] **Step 3: Validate the manifest**

Run: `kubectl apply --dry-run=client -f k8s/llm-analyst.yaml`
Expected: `deployment.apps/llm-analyst configured (dry run)` with no schema errors.

- [ ] **Step 4: Document in the README**

In `llm-analyst/README.md`, add a new section after "## Output":

```markdown
## A/B Test: Local vs Claude (optional)

When `CLAUDE_ENABLED=1`, each analysis also runs through the Claude API (Haiku 4.5)
on the same prompt — a *shadow* run. Both outputs are written to the `llm_ab_runs`
table (`provider` = `local` | `claude`, paired by `run_id`) for head-to-head comparison.
The local model remains canonical: it always produces the `facts` insights, and Claude
never blocks or replaces it.

**Usage caps (never exceeds free-tier limits):**
- Daily request cap (`CLAUDE_DAILY_REQUEST_CAP`, default 50) — counted from `llm_ab_runs`.
- Rolling-60s rate limiter: `CLAUDE_RPM` (5), `CLAUDE_ITPM` (10000), `CLAUDE_OTPM` (4000).
  Over-limit jobs *wait*; the local path is unaffected. If the queue backs up past
  `CLAUDE_QUEUE_MAXSIZE` (64), excess shadow jobs are dropped.

When the daily cap is hit or any Claude call fails, the service simply keeps running
on local output (fall-back-to-local).

| Env var | Default | Description |
|---|---|---|
| `CLAUDE_ENABLED` | `0` | Set `1` to enable the Claude A/B arm |
| `CLAUDE_MODEL` | `claude-haiku-4-5` | Claude model for the API arm |
| `CLAUDE_DAILY_REQUEST_CAP` | `50` | Max Claude calls per day |
| `CLAUDE_RPM` / `CLAUDE_ITPM` / `CLAUDE_OTPM` | `5` / `10000` / `4000` | Per-minute rate limits |
| `CLAUDE_QUEUE_MAXSIZE` | `64` | Bounded shadow-job queue |
| `ANTHROPIC_API_KEY` | (secret) | Anthropic API key |

### Schedule (scattered to avoid CPU/queue overlap)

| Analysis | Time (UTC) | Env var |
|---|---|---|
| Room digests | 04:00 | `DIGEST_HOUR_UTC` |
| Room thermal | 05:00 | `THERMAL_HOUR_UTC` |
| Battery | 06:00 | `BATTERY_HOUR_UTC` |
| Anomaly | every 30 min at :15/:45 | `ANOMALY_INTERVAL_MINUTES`, `ANOMALY_MINUTE_OFFSET` |

### Comparing results

```sql
SELECT run_id, analysis_type, provider, room_name, left(output, 80), output_tokens, latency_ms
FROM llm_ab_runs
WHERE ts > now() - interval '1 day'
ORDER BY run_id, provider;
```
```

- [ ] **Step 5: Final full-suite run**

Run: `uv run pytest llm-analyst/tests -v`
Expected: all tests PASS

- [ ] **Step 6: Commit**

```bash
git add k8s/secrets.yaml k8s/secrets.yaml.example k8s/llm-analyst.yaml llm-analyst/README.md
git commit -m "feat: deploy config + docs for llm-analyst Claude A/B"
```

---

## Rollout (after merge)

1. Deploy with `CLAUDE_ENABLED=0` (inert) — confirm scattered schedule in logs, local insights unchanged.
2. Set the real `ANTHROPIC_API_KEY` in `k8s/secrets.yaml`; confirm Pi 5 node egress to `api.anthropic.com:443`.
3. Flip `CLAUDE_ENABLED=1`, `just build-deploy llm-analyst`.
4. Watch metrics: `llm_claude_requests_total`, `llm_claude_throttle_wait_seconds`, `llm_claude_budget_skipped_total`, `llm_claude_daily_budget_remaining`.
5. Compare outputs via the `llm_ab_runs` query above.

## Notes / deferred (from spec)

- **Prompt caching** of the knowledge-base prefix — deferred (spend already ~$3–5/mo at Haiku rates).
- **Automated quality scoring** — out of scope; `llm_ab_runs` holds the raw data.
- **Batch API / web-search / Files API** limits — not used by this design; extend `RateLimiter` if added.
