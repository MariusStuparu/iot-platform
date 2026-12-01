# llm-analyst A/B Test: Local Phi-3.5 vs Claude API — Design

**Date:** 2026-06-15
**Service:** `llm-analyst`
**Status:** Approved design, pending implementation plan

## Goal

Add the ability to A/B test the on-cluster local LLM (Phi-3.5 Mini via `llama.cpp`)
against the Claude API on identical inputs, so insight quality can be compared
head-to-head. Claude usage must be hard-capped and rate-throttled so the
free/low-credit budget is never exceeded.

## Decisions

| Decision | Choice |
|---|---|
| A/B mode | **Shadow dual-run** — both providers run on the same prompt; both outputs stored |
| Cap behavior | **Fall back to local** — Claude stops when capped/erroring; local always produces insights |
| Claude model | **Haiku 4.5** (`claude-haiku-4-5`) — cheapest, well-suited to short summaries |
| Volume budget | **Daily request count** (default 50/day) |
| Comparison store | **Dedicated A/B table** (`llm_ab_runs`) |
| Rollout | **Opt-in** via `CLAUDE_ENABLED=false` default — deploying the code is inert until flipped on |

## Background

`llm-analyst` runs four analysis tasks, all funneling through a single function
`src/llm.py::generate(system_prompt, user_prompt, max_tokens)` which calls a local
`llama_cpp.Llama`. Tasks: `room_digest`, `room_thermal`, `battery`, `anomaly_check`.
Output is written to the `facts` table; `src/metrics.py` already labels metrics by
`analysis_type`. There are 7 rooms (6 indoor + Exterior). Currently a single
`_digest_loop` runs digest + thermal + battery back-to-back at `DIGEST_HOUR_UTC`
(04:00), and `_anomaly_loop` runs every 30 minutes.

The single `generate()` chokepoint is the seam this design builds on: introducing
a provider abstraction behind it leaves `analysis.py` formatting/SQL and the
fact-writing / NO_INSIGHT logic untouched.

## Architecture (Approach A: provider interface + decoupled shadow worker)

```
analysis.py (unchanged formatting/SQL)
   │  await run_generation(analysis_type, system, user, max_tokens, room)
   ▼
runner.run_generation
   ├─ LocalProvider.generate()  ── runs synchronously, returns canonical text ──▶ caller
   │       └─ logs local row to llm_ab_runs
   └─ enqueue(prompt + run_id) on bounded asyncio.Queue  ── returns immediately
                                  │
                                  ▼
        Claude consumer task (single, in TaskGroup)
           ├─ daily-cap check (count from llm_ab_runs)
           ├─ RateLimiter.acquire()  ── waits for RPM/ITPM/OTPM slot
           ├─ ClaudeProvider.generate()  ── AsyncAnthropic, Haiku 4.5
           └─ logs claude row to llm_ab_runs (+ actual usage), RateLimiter.record()
```

The Claude arm is **fully decoupled** from the local path: local runs, writes its
fact, and returns before any throttling wait. Claude failures, backpressure, or a
hit cap never affect local insight production.

### 1. `src/providers.py` (new)

```python
@dataclass(frozen=True)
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
```

- `LocalProvider.generate` — wraps the existing `create_chat_completion` call in
  `loop.run_in_executor(None, ...)` so the blocking inference no longer stalls the
  event loop. Reads token counts from `response["usage"]`.
- `ClaudeProvider.generate` — `AsyncAnthropic().messages.create(model="claude-haiku-4-5",
  max_tokens=..., system=..., messages=[{"role": "user", "content": user}])`. No
  `thinking` or sampling params. Reads `response.usage`. Treats
  `stop_reason == "refusal"` as a failed sample (logged, not stored as a valid output).

### 2. `src/runner.py` (new) — `run_generation`

1. `run_id = uuid4()` ties the local + Claude rows for the same input.
2. Run `LocalProvider` always; insert its `llm_ab_runs` row; return the local text to
   the caller (canonical — fact-writing/NO_INSIGHT logic in `analysis.py` unchanged).
3. If `settings.claude_enabled`, enqueue `(run_id, analysis_type, room, system, user,
   max_tokens)` on the bounded queue. If the queue is full, drop and increment
   `llm_claude_budget_skipped_total{reason="queue_full"}`.

`analysis.py` call sites change only from `generate(SYS, prompt, max_tokens)` to
`await run_generation(analysis_type=..., system=SYS, user=prompt, max_tokens=..., room=...)`.

### 3. `src/claude_worker.py` (new) — single consumer task

Drains the queue one item at a time (sequential → race-free rate limiting):

1. Daily-cap check: `SELECT count(*) FROM llm_ab_runs WHERE provider='claude' AND
   ts >= date_trunc('day', now() AT TIME ZONE 'utc')`. If `>= claude_daily_request_cap`,
   skip and increment `llm_claude_budget_skipped_total{reason="daily_cap"}`.
2. `await rate_limiter.acquire(est_input_tokens, reserved_output=max_tokens)` — waits
   for a slot (observed via `llm_claude_throttle_wait_seconds`).
3. `ClaudeProvider.generate()` inside `try/except` — any exception is logged +
   `llm_claude_errors_total`, never propagated. SDK auto-retries 429/5xx as a safety net.
4. Insert the claude `llm_ab_runs` row with actual usage; `rate_limiter.record(actual_in, actual_out)`.

Added to the `main.py` `TaskGroup` alongside the analysis loops.

### 4. `src/throttle.py` (new) — `RateLimiter`

Enforces three rolling 60-second windows **simultaneously** (Anthropic entry-tier limits):

```python
class RateLimiter:
    # window: deque[(ts, input_tokens, output_tokens)]
    async def acquire(self, est_input_tokens: int, reserved_output: int) -> None:
        # evict entries older than 60s, then asyncio.sleep until ALL hold:
        #   len(window)               <  claude_rpm     (5)
        #   sum(input)  + est_input   <= claude_itpm    (10_000)
        #   sum(output) + reserved    <= claude_otpm    (4_000)
    def record(self, input_tokens: int, output_tokens: int) -> None:
        # append actual usage, reconciling the pre-call reservation
```

- **Input estimate before the call:** conservative `ceil(len(system+user)/3.5)` heuristic
  — deliberately avoids a `count_tokens` request (which would itself consume an API call).
  Reconciled against `response.usage.input_tokens` after.
- **Output:** reserve `max_tokens` up front, reconcile with `usage.output_tokens` after.
- **Throttle = wait, not drop.** Over-limit means the consumer sleeps until a slot frees.
  Drops happen only on queue overflow (step 3 above), never on rate limiting.

Why these three and not the others the user listed: this design issues only synchronous
Messages API calls. **Batch API (5 req/min), web-search tool (30/sec), and Files API
(500 GB)** limits do not apply to this call path. If those features are added later, the
limiter must be extended.

#### Limit interaction (rationale)

With `max_tokens <= 256`, OTPM (4k) permits ~15 calls/min — never the bottleneck. RPM (5)
and ITPM (10k) bind, and they interact: a ~2K-token prompt × 5 = 10K hits both at once; a
~3K-token prompt trips ITPM at ~3 calls/min, before RPM. Hence per-call input reservation
is required — gating on request count alone would overrun ITPM.

### 5. Scattered scheduling (`src/main.py`, `src/config.py`)

Replace the combined `_digest_loop` with a generic `_daily_loop(hour, coro)` helper spawned
once per daily analysis, so the three daily analyses no longer overlap. This spreads the
Pi's CPU inference bursts and lets each batch clear the rate-limit window before the next.

| Analysis | Default time (UTC) | Config |
|---|---|---|
| Room digests | 04:00 | `digest_hour_utc=4` (existing) |
| Room thermal (weather) | 05:00 | `thermal_hour_utc=5` (new) |
| Battery | 06:00 | `battery_hour_utc=6` (new) |
| Anomaly check | every 30 min at :15 / :45 | `anomaly_interval_minutes=30` (existing) + `anomaly_minute_offset=15` (new) |

Startup catch-up: keep the existing single initial `run_room_digests` only (not a 3-way
burst); thermal and battery run at their scheduled hours.

### 6. `llm_ab_runs` table (new)

Regular table (low volume, ~15–60 rows/day). **Owned solely by `llm-analyst`** — it is the
only reader and writer — so it is *not* added to `db/init.sql`. Created idempotently at
`llm-analyst` startup via `CREATE TABLE IF NOT EXISTS` (the resilience-guard pattern used
elsewhere in the project). The table doubles as the daily-cap ledger.

```sql
CREATE TABLE IF NOT EXISTS llm_ab_runs (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts            TIMESTAMPTZ NOT NULL DEFAULT now(),
    run_id        UUID        NOT NULL,        -- pairs local + claude on identical input
    analysis_type TEXT        NOT NULL,        -- room_digest | room_thermal | battery | anomaly_check
    provider      TEXT        NOT NULL,        -- local | claude
    model         TEXT        NOT NULL,
    room_name     TEXT,
    output        TEXT        NOT NULL,
    is_no_insight BOOLEAN     NOT NULL,
    input_tokens  INT,
    output_tokens INT,
    latency_ms    INT
);
CREATE INDEX IF NOT EXISTS idx_llm_ab_runs_provider_ts ON llm_ab_runs (provider, ts);
CREATE INDEX IF NOT EXISTS idx_llm_ab_runs_run_id ON llm_ab_runs (run_id);
```

### 7. Config additions (`src/config.py`)

```python
claude_enabled: bool = False              # opt-in
anthropic_api_key: str = ""               # from k8s secret
claude_model: str = "claude-haiku-4-5"
claude_daily_request_cap: int = 50        # volume guard (per day)
claude_rpm: int = 5                       # rate guards (per minute)
claude_itpm: int = 10_000
claude_otpm: int = 4_000
claude_queue_maxsize: int = 64
thermal_hour_utc: int = 5
battery_hour_utc: int = 6
anomaly_minute_offset: int = 15
```

### 8. Metrics additions (`src/metrics.py`)

- Add a `provider` label to existing counters/histogram (`local` | `claude`).
- `llm_claude_requests_total` (counter)
- `llm_claude_errors_total` (counter)
- `llm_claude_budget_skipped_total{reason}` (`daily_cap` | `queue_full`)
- `llm_claude_throttle_wait_seconds` (histogram)
- `llm_claude_daily_budget_remaining` (gauge)

### 9. Deployment

- Add `anthropic` to `llm-analyst/pyproject.toml` dependencies.
- Add `ANTHROPIC_API_KEY` to `k8s/secrets.yaml` (+ `.example`) and wire it into
  `k8s/llm-analyst.yaml` env, plus `CLAUDE_ENABLED` (default `"false"`).
- Confirm the Pi 5 node has outbound HTTPS egress to `api.anthropic.com`.

## Error handling

- Claude exceptions never propagate — caught in the consumer, logged, counted; local
  path unaffected.
- `stop_reason == "refusal"` → failed sample (logged + counted), no `llm_ab_runs` claude row.
- Daily cap hit → skip + count.
- Queue full → drop + count.
- SDK auto-retry (429/5xx) is the safety net behind the proactive rate limiter.

## Out of scope (flagged for later)

- **Prompt caching** of the knowledge base prefix (~90% cheaper on the cached span). Real but
  minor — spend is already ~$3–5/mo at Haiku rates; revisit if switching to a pricier model.
- **Automated "which provider won" scoring.** `llm_ab_runs` captures the raw data; judging
  quality is a separate task.
- **Batch API, web-search tool, Files API** throttling — unused by this design; extend the
  limiter if those features are added.

## File change summary

| File | Change |
|---|---|
| `llm-analyst/src/providers.py` | **New** — `Provider` protocol, `LocalProvider`, `ClaudeProvider`, `GenResult` |
| `llm-analyst/src/throttle.py` | **New** — `RateLimiter` (RPM/ITPM/OTPM rolling windows) |
| `llm-analyst/src/runner.py` | **New** — `run_generation` (local + enqueue) |
| `llm-analyst/src/claude_worker.py` | **New** — single queue consumer (cap + throttle + call + log) |
| `llm-analyst/src/analysis.py` | `generate(...)` → `await run_generation(...)` at 4 call sites; pass `analysis_type`/`room` |
| `llm-analyst/src/main.py` | Generic `_daily_loop(hour, coro)`; spawn digest/thermal/battery/anomaly + Claude consumer in TaskGroup |
| `llm-analyst/src/config.py` | New Claude + schedule settings |
| `llm-analyst/src/db.py` | `ensure_llm_ab_runs_table()`; `insert_ab_run()`; daily Claude count query |
| `llm-analyst/src/metrics.py` | `provider` label + new Claude metrics |
| `llm-analyst/src/llm.py` | Existing `generate()` logic moves into `LocalProvider`; prompts stay |
| `llm-analyst/pyproject.toml` | Add `anthropic` |
| `k8s/secrets.yaml(.example)`, `k8s/llm-analyst.yaml` | `ANTHROPIC_API_KEY`, `CLAUDE_ENABLED` |
| `llm-analyst/README.md` | Document A/B mode, budget, throttle, schedule |
