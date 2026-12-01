# IoT Dashboard

A SolidJS + Tailwind CSS web dashboard for the IoT sensor platform. Displays live facts from the fact engine and materialized views from TimescaleDB via the FastAPI `@api/`.

## Stack

- **SolidJS** — fine-grained reactive UI (signals, no virtual DOM)
- **Tailwind CSS v4** — utility classes via Vite plugin
- **Vite** — dev server + build

## Getting Started

```bash
cd dashboard
pnpm install
pnpm dev        # dev server on http://localhost:5173
```

The Vite dev server proxies all `/health`, `/devices`, `/facts`, `/insights`, `/readings`, `/aggregates` requests to `http://localhost:8000` (the FastAPI API). Make sure the API is reachable — either locally or via `kubectl port-forward svc/api 8000:8000`.

## Production Build

```bash
pnpm build      # outputs to dashboard/dist/
pnpm preview    # preview the production build locally
```

Serve `dist/` with any static file server (nginx, Caddy, etc.).

## Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `VITE_API_BASE` | `''` (same origin) | Override the API base URL |

Set in a `.env.local` file:
```
VITE_API_BASE=http://192.168.1.100:8000
```

## Layout

```
src/
├── index.jsx       # SolidJS mount point
├── App.jsx         # Tab routing, resource polling, dismiss state
├── api.js          # Fetch helpers + fact normalization
├── styles.css      # CSS variables (dark/light theme) + component styles
├── TopBar.jsx      # Header: health status, fact count, device count
├── FactsTab.jsx    # Facts feed: filter, group-by, select, bulk dismiss
├── InsightsTab.jsx # LLM insights (7 days): provenance badge + A/B compare panel
├── MetricsTab.jsx  # Materialized views: temperature, power, motion, lights + battery forecasts
└── gauges.jsx      # Dial, RangeSlider, Sparkline, BatteryBar primitives
```

## Insights Tab

Shows `llm_*` facts from the last 7 days via `/insights/llm`, grouped by day.

Each insight is badged with the provider and model that authored it. `llm-analyst`
runs the local model as canonical and Claude as a shadow on the same prompt, so
today every stored insight reads `local` — only the local output becomes a fact.
The Claude half is recovered from `llm_ab_runs` and shown behind the *Compare*
disclosure, making this the read-side of the A/B test.

Insights are fetched separately from the Facts feed rather than by widening its
window: the same 7 days holds ~80 insights but ~3000 rule-facts.

## Polling Intervals

| Data | Interval |
|------|----------|
| `/health` | 30 s |
| `/facts` | 60 s |
| `/insights/llm` | 60 s |
| `/aggregates/hourly` + `/devices` | 5 min |

## Battery Cards

The Metrics tab's battery cards read ml-analyst's `ml_forecast_battery` facts (`/facts?fact_type=ml_forecast_battery`,
last 2 days, newest per device) and show the level, the replacement date at 10%, the drain rate and which fit produced
it (`trend` or `recent`). Nothing is derived in the browser. The old card divided the level by `batteries_drain.daily_drain`,
a within-day range over a once-a-day poll, so it swung between 0 ("999 days") and a whole coarse step ("9 days").
A battery device the aggregate knows but no forecast covers yet still shows its level, marked "no forecast yet".
Cards sort soonest replacement first. See `ml-analyst/README.md` § Battery Forecasts.
