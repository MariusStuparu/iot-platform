# LLM Analyst

LLM-powered home intelligence service for the IoT Sensor Platform. Runs a quantized Qwen3 4B Instruct (2507) model on the Raspberry Pi 5 via `llama.cpp` to generate natural-language insights from
sensor data.

> **Model choice.** Q4_K_M, not a lower quant: the previous Phi-3.5 Mini Q2_K was degraded to the point of answering `NO_INSIGHT` on 476/479 anomaly checks. Qwen3 uses grouped-query attention (8 KV
> heads vs Phi-3.5's 32), so despite ~1 GB more weights the total footprint is roughly unchanged — the KV cache shrinks by more than the weights grow. The `-Instruct-` 2507 release is the **non-thinking
** variant; the thinking variant would prefix replies with `<think>` blocks and break the anchored `^NO_INSIGHT\b` match.

## What It Does

The service runs three analysis tasks:

### Room Digests (`llm_room_digest`)

Runs once daily at 04:00 UTC (configurable). Iterates over each room and collects its last 24 hours of data (temperatures, batteries, motion, lights, recent facts). Produces a concise per-room
natural-language summary highlighting anomalies and actionable items. One fact is written per room.

### Anomaly Correlation (`llm_anomaly_insight`)

Runs every 30 minutes (configurable). Examines recent facts from the rule engine and correlates them with current sensor context. Only produces output when it finds a genuine cross-device or
cross-room correlation — responds with `NO_INSIGHT` for routine data, avoiding noise.

### Room Thermal Analysis (`llm_room_thermal`)

Runs daily at 05:00 UTC and **narrates only** — the thermal findings are computed by ml-analyst (`ml_thermal_room`, see
`ml-analyst/README.md` § Thermal Assessment). For each room whose assessment carries a flag (`cooling_faster`,
`heating_demand_up`) or an event (opening while heating, long opening in the cold, Tado open-window, A/C cooling against
the radiator), the model gets those already-measured findings and turns them into a short note. Rooms with nothing
flagged are skipped **without an LLM call** (`llm_thermal_rooms_skipped_total`); on a quiet day the run costs nothing.

The previous version asked the model to judge insulation from a 24h avg/min/max per sensor. That input cannot answer
the question (no time series, no door events, heating ignored): it returned `NO_INSIGHT` on 396 of 401 runs
(2026-06 → 10) and the 5 insights it stored reasoned backwards ("indoor warmer than outdoor → poor insulation").

## Output

All results are written to the existing `facts` table with these fact types:

- `llm_room_digest` — per-room daily summary
- `llm_anomaly_insight` — correlated anomaly narratives
- `llm_room_thermal` — narration of a flagged `ml_thermal_room` (metadata carries `flags`, `event_types`, `issued_for`)

These appear in the API via `GET /facts?fact_type=llm_room_digest` etc.

## A/B Test: Local vs Claude (optional — currently OFF)

> **Disabled 2026-09-09.** The deployment runs `CLAUDE_ENABLED=0`: only the local
> Qwen3-4B arm runs. The code below is intact and dormant — flipping the env var
> back to `1` restores it, no rebuild needed. Local runs keep landing in
> `llm_ab_runs` as `provider = 'local'`; only the `claude` rows stop.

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

| Env var                                      | Default                | Description                          |
|----------------------------------------------|------------------------|--------------------------------------|
| `CLAUDE_ENABLED`                             | `0`                    | Set `1` to enable the Claude A/B arm |
| `CLAUDE_MODEL`                               | `claude-haiku-4-5`     | Claude model for the API arm         |
| `CLAUDE_DAILY_REQUEST_CAP`                   | `50`                   | Max Claude calls per day             |
| `CLAUDE_RPM` / `CLAUDE_ITPM` / `CLAUDE_OTPM` | `5` / `10000` / `4000` | Per-minute rate limits               |
| `CLAUDE_QUEUE_MAXSIZE`                       | `64`                   | Bounded shadow-job queue             |
| `ANTHROPIC_API_KEY`                          | (secret)               | Anthropic API key                    |

### Schedule (scattered to avoid CPU/queue overlap)

| Analysis     | Time (UTC)              | Env var                                             |
|--------------|-------------------------|-----------------------------------------------------|
| Room digests | 04:00                   | `DIGEST_HOUR_UTC`                                   |
| Room thermal | 05:00                   | `THERMAL_HOUR_UTC`                                  |
| Battery      | 06:00                   | `BATTERY_HOUR_UTC`                                  |
| Anomaly      | every 30 min at :15/:45 | `ANOMALY_INTERVAL_MINUTES`, `ANOMALY_MINUTE_OFFSET` |

### Comparing results

```sql
SELECT run_id, analysis_type, provider, room_name, left(output, 80), output_tokens, latency_ms
FROM llm_ab_runs
WHERE ts > now() - interval '1 day'
ORDER BY run_id, provider;
```

## Prompt Caching

Both arms are instrumented for prompt-cache effectiveness. `llm_ab_runs` carries
`cache_read_tokens` (input tokens served from cache) and `cache_write_tokens`
(tokens written at a price premium — Claude only), alongside the Prometheus
counters `llm_prompt_tokens_cached_total` / `llm_prompt_tokens_uncached_total` /
`llm_cache_write_tokens_total`, all labelled by provider.

**The two providers count prompt tokens in opposite directions.** Claude's
`input_tokens` is the *uncached remainder* — the full prompt is
`input_tokens + cache_read_tokens + cache_write_tokens`. llama.cpp's
`prompt_tokens` is the *whole* prompt, reused prefix included. `prompt_token_split()`
in `providers.py` normalises the two; don't sum the raw columns across providers.

### Local (Qwen3) — KV prefix reuse, always on

`llama.cpp` automatically reuses the longest token prefix already resident in
the KV cache and evaluates only the remainder (`llama.py`, `Llama.generate`).
No configuration enables it — it is a property of holding one long-lived `Llama`
instance. It pays off most in the per-room loops, where consecutive calls share
the system prompt (~150–190 tokens of a ~2.4k prompt).

A repeat prompt tops out at `prompt_tokens - 1` reused: `generate()` matches
against `tokens[:-1]`, so the final token is always re-evaluated.

The saved-state cache (`Llama.set_cache()`) is deliberately **not** enabled. A
single `LlamaState` at this context size is several hundred MiB, and the pod has
a documented history of silent cgroup page eviction — see Resource Usage.

### Claude — dormant under Haiku 4.5

The system block carries a `cache_control: {"type": "ephemeral"}` breakpoint.
Render order is `tools → system → messages`, so it caches everything ahead of
the volatile per-run payload.

**It does not currently fire, by design.** Prompt caching only engages once the
cached prefix reaches the model's minimum cacheable length, and
`claude-haiku-4-5`'s floor is **4096 tokens**. The system prompts here are
144–188 tokens and complete prompts peak near 2.6k, so the API declines to cache
— silently, with no error, reporting zeros. The instrumentation exists to make
that visible and to show the moment it changes:

```sql
-- flat zeros = cache dormant; non-zero cache_read_tokens = it engaged
SELECT provider, model,
       sum(cache_read_tokens)  AS from_cache,
       sum(cache_write_tokens) AS written,
       sum(input_tokens)       AS uncached
FROM llm_ab_runs
WHERE ts > now() - interval '7 days'
GROUP BY 1, 2;
```

Making it fire requires both a model with a lower floor (Sonnet 5 = 1024, Opus 5
= 512) *and* a prefix large enough to clear it — the full knowledge base is only
~2.9k tokens. That trade was declined: it would give the Claude arm more context
than the local arm and break `llm_ab_runs` as a clean model comparison.

## Model

**Qwen3-4B Instruct 2507** (4B parameters), quantized to Q4_K_M (~2.3 GiB):

- Runs on CPU via `llama-cpp-python`, built for Cortex-A76 (NEON + dotprod)
- On a Raspberry Pi 5: ~21 tok/s prompt eval, ~1 tok/s generation. A typical room
  digest (~1.9k prompt tokens, ~70 generated) takes ~150 s
- 3584 token context window
- Temperature 0.3 for consistent, factual output

The model file is stored on a PersistentVolumeClaim and downloaded via a one-time Kubernetes Job. It is not baked into the Docker image.

## Knowledge Base

`knowledge/devices.json` contains device metadata, optimal ranges, and troubleshooting tips. This is included in the LLM prompt to give it context about specific devices. Edit this file to match your
actual devices and preferences.

## Configuration

| Environment Variable       | Default                                      | Description                                                                 |
|----------------------------|----------------------------------------------|-----------------------------------------------------------------------------|
| `POSTGRES_HOST`            | `localhost`                                  | TimescaleDB hostname                                                        |
| `POSTGRES_PORT`            | `5432`                                       | TimescaleDB port                                                            |
| `POSTGRES_USER`            | `postgres`                                   | Database user                                                               |
| `POSTGRES_PASSWORD`        | (empty)                                      | Database password                                                           |
| `POSTGRES_DB`              | `iot_sensors`                                | Database name                                                               |
| `MODEL_PATH`               | `/models/qwen3-4b-instruct-2507-Q4_K_M.gguf` | Path to GGUF model file                                                     |
| `MODEL_CONTEXT_SIZE`       | `3584`                                       | LLM context window size (largest real prompt is ~2.4k + 256 out)            |
| `MODEL_THREADS`            | `3`                                          | CPU threads — leave headroom under the pod's CPU limit (see Resource Usage) |
| `MODEL_MAX_TOKENS`         | `256`                                        | Max output tokens per generation                                            |
| `DIGEST_HOUR_UTC`          | `4`                                          | Hour (UTC) for the daily digest                                             |
| `ANOMALY_INTERVAL_MINUTES` | `30`                                         | Minutes between anomaly checks                                              |
| `KNOWLEDGE_FILE`           | `/app/llm-analyst/knowledge/devices.json`    | Path to knowledge base JSON                                                 |

## Deployment

### First-time setup

1. Apply the PVC and model download job:
   ```bash
   kubectl apply -f k8s/llm-analyst.yaml
   ```
   The `download-model` Job will fetch the GGUF file (~2.3 GB) to the PVC. Monitor with:
   ```bash
   kubectl -n iot logs -f job/download-model
   ```

2. Build and deploy:
   ```bash
   just build-deploy llm-analyst
   ```

### Subsequent deploys

```bash
just build-deploy llm-analyst
```

## Resource Usage

| Resource         | Request           | Limit                       |
|------------------|-------------------|-----------------------------|
| CPU              | 500m              | 3500m (burst for inference) |
| Memory           | 3 GiB             | 5 GiB                       |
| Disk (model PVC) | 5 GiB (requested) | —                           |

Roughly 2.3 GiB of weights plus ~0.5 GiB of KV cache at `MODEL_CONTEXT_SIZE=3584`
(144 KiB/token — 36 layers × 8 KV heads × 128 dim × 2 × fp16), all anonymous
memory, plus page cache for the mmap'd GGUF. The 5 GiB limit exists so that page
cache survives: at 4 GiB the cgroup hit its limit thousands of times and evicted
model pages mid-inference. Watch for that with:

```bash
kubectl -n iot exec deploy/llm-analyst -- cat /sys/fs/cgroup/memory.events
```

A rising `max` counter with `oom_kill 0` means it is surviving by thrashing —
slow generation, no crash, invisible to `kubectl top`.

**Leave headroom between `MODEL_THREADS` and the CPU limit.** llama.cpp spin-waits
at a barrier between tensor ops, so if the cgroup quota is exhausted mid-layer
*every* thread stalls until the next scheduling period — the penalty is far worse
than the throttled fraction suggests. Measured: 4 threads under 3000m throttled 87%
of periods; 3 threads under 3000m still throttled 73%, because the asyncio loop and
metrics server also need CPU; 3 threads under 3500m dropped throttled *time* to
2.7%. Judge by `throttled_usec ÷ usage_usec`, not by the period count — the two
diverge, and only the time ratio tracks latency. Check with:

```bash
kubectl -n iot exec deploy/llm-analyst -- cat /sys/fs/cgroup/cpu.stat
```

The PVC is served by `local-path`, which does not enforce the requested size — the
superseded Phi-3.5 GGUFs are still on disk and are kept as rollback targets.

## Development

```bash
# Install dependencies (from repo root)
uv sync

# Run locally (needs a local TimescaleDB and a GGUF model file)
MODEL_PATH=./models/qwen3-4b-instruct-2507-Q4_K_M.gguf \
POSTGRES_HOST=localhost \
uv run --package llm-analyst python -m src.main
```
