# LLM Insight Provenance + 7-Day Insights View

**Date:** 2026-07-28
**Status:** Approved, implementing

## Problem

The dashboard shows LLM insights as facts with a `fact_type` starting `llm_`, but nothing records which model produced them. Separately, the feed only covers the last 24 hours.

The A/B design complicates the first half of that request. `runner.run_generation` always runs `LocalProvider` as the canonical author — its text is what `insert_fact` stores. `ClaudeProvider` runs as a shadow in `claude_worker`, and its output lands only in `llm_ab_runs`. So the literal answer to "which LLM was used" is always `local`.

The `run_id` that pairs a local run with its Claude shadow is generated in `run_generation`, used for both `insert_ab_run` calls, then discarded — it never reaches the fact. `facts` and `llm_ab_runs` have no foreign key.

## Decisions

1. **Show both variants.** Badge each insight with its authoring model, and surface the Claude shadow output for the same prompt behind a disclosure. The dashboard becomes the A/B comparison UI.
2. **Dedicated Insights tab.** The Facts feed is a triage UI (group, multi-select, bulk dismiss) sized for ~3000 short rule-facts. Insights are ~81 prose paragraphs you read. Separate tabs; the Facts feed keeps its 24h window unchanged.
3. **`run_id` in fact metadata going forward, exact-text join for history.** Verified: all 81 existing LLM facts in the last 7 days match a `local` row in `llm_ab_runs` on `output = description` exactly, because the runner stores the text verbatim in both tables. So history works with no backfill script.

## Design

### llm-analyst

`run_generation` returns a frozen `GenOutcome(text, run_id)` instead of a bare `str`. The four call sites in `analysis.py` (lines 134, 171, 225, 286) unpack `.text` for their `NO_INSIGHT` checks and add `"run_id": str(outcome.run_id)` to their existing metadata dicts.

No migration — `facts.metadata` is already JSONB.

### API

`/insights/llm` gains additive fields via `LlmInsightResponse(FactResponse)`: `provider`, `model`, `run_id`, and a nullable `shadow` object carrying the Claude output plus its `is_no_insight` flag, latency and token counts.

The join prefers metadata `run_id` and falls back to exact text match:

```sql
LEFT JOIN LATERAL (
  SELECT * FROM llm_ab_runs r
  WHERE r.provider = 'local'
    AND (r.run_id = (f.metadata->>'run_id')::uuid
      OR (f.metadata->>'run_id' IS NULL AND r.output = f.description))
  ORDER BY r.ts DESC LIMIT 1
) local_run ON TRUE
```

`LEFT JOIN LATERAL` rather than a plain join because the text fallback can match multiple rows; a plain join would multiply the result set, turning one fact into several cards. The lateral collapses to one row per fact at the join. `ORDER BY ts DESC LIMIT 1` makes it deterministic on duplicate text.

`/insights/llm/summary` is untouched — `fibaro/FibaroLlmInsightsBridge.lua:333` depends on its flat shape. The list endpoint has no existing consumer, so enriching it is safe.

### Dashboard

- `api.js` — `fetchInsights()` against `/insights/llm?from=<7d>&limit=1000`, plus `normalizeInsight()`.
- `App.jsx` — third tab, polled on the existing 60s `POLL_FACTS` interval.
- `InsightsTab.jsx` — day-grouped, type filter chips from the distinct fact types present, provider badge per card, collapsed `Compare with <model>` disclosure expanding to the shadow output and its stat line. Shadow runs that returned `NO_INSIGHT` say so explicitly.
- `styles.css` — `.badge--local` / `.badge--claude`, `.compare` panel, reusing the existing `.grp` / `.tag` / `.seg` vocabulary.

## Testing

- llm-analyst: update the 3 `test_runner.py` tests and the `test_analysis_wiring.py` fake for the new return type; add one asserting `run_id` reaches fact metadata.
- API: fact with metadata `run_id` pairs correctly; legacy fact pairs via text fallback; duplicate outputs yield exactly one row.

## Notes

- Touches llm-analyst, so it needs a rebuild and redeploy — not just API and dashboard. Keep `Recreate` strategy on any manifest touched (K3s rolling updates are broken on this cluster).
- `llm_ab_runs` has no retention policy, unlike `facts` at 90 days. Not a problem at ~795 rows; it grows unbounded.
