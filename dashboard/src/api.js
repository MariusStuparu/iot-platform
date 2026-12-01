const BASE = import.meta.env.VITE_API_BASE ?? '';

async function request(path, params = {}) {
  const url = new URL(BASE + path, location.href);
  Object.entries(params).forEach(([k, v]) => v != null && url.searchParams.set(k, String(v)));
  const res = await fetch(url);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText} — ${path}`);
  // An unproxied route hits the nginx SPA fallback, which answers 200 text/html.
  // Without this check that surfaces as an opaque JSON parse error.
  if (!res.headers.get('content-type')?.includes('application/json')) {
    throw new Error(`${path} returned HTML, not JSON — API route not proxied?`);
  }
  return res.json();
}

export const fetchHealth = () => request('/health');
export const fetchDevices = () => request('/devices');

export const fetchFacts = () =>
  request('/facts', {
    from: new Date(Date.now() - 86_400_000).toISOString(),
    limit: 300,
  });

export const INSIGHT_WINDOW_DAYS = 7;

// Separate from fetchFacts: insights are ~80 rows over 7 days, while the same
// window holds ~3000 rule-facts. Widening the facts query would pull all of them.
export const fetchInsights = () =>
  request('/insights/llm', {
    from: new Date(Date.now() - INSIGHT_WINDOW_DAYS * 86_400_000).toISOString(),
    limit: 1000,
  });

// One fact per battery device per day from ml-analyst's regression (ml-analyst/src/battery.py).
// Two days back so a late or skipped run still leaves yesterday's forecast on screen.
export const fetchBatteryForecasts = () =>
  request('/facts', {
    fact_type: 'ml_forecast_battery',
    from: new Date(Date.now() - 2 * 86_400_000).toISOString(),
    limit: 200,
  });

export const fetchAggregates = () => {
  const from = new Date(Date.now() - 86_400_000).toISOString().slice(0, 10); // YYYY-MM-DD
  return request(`/aggregates/hourly/from/${from}/limit/10000`);
};

export function normalizeFact(f) {
  const meta = f.metadata_ ?? f.metadata ?? {};
  return {
    id: f.id,
    time: new Date(f.time),
    device_id: f.device_id ?? null,
    device_name: meta.device_name ?? f.device_name ?? null,
    room_name: meta.room_name ?? f.room_name ?? null,
    device_type: meta.device_type ?? f.device_type ?? null,
    fact_type: f.fact_type,
    description: f.description ?? '',
  };
}

export function normalizeInsight(i) {
  const meta = i.metadata ?? {};
  const s = i.shadow;
  return {
    id: i.id,
    time: new Date(i.time),
    fact_type: i.fact_type,
    kind: i.fact_type.replace(/^llm_/, ''),
    room_name: meta.room_name ?? null,
    description: i.description ?? '',
    provider: i.provider ?? null,
    model: i.model ?? null,
    run_id: i.run_id ?? null,
    shadow: s
      ? {
          provider: s.provider,
          model: s.model,
          output: s.output ?? '',
          isNoInsight: !!s.is_no_insight,
          latencyMs: s.latency_ms ?? null,
          inputTokens: s.input_tokens ?? null,
          outputTokens: s.output_tokens ?? null,
        }
      : null,
  };
}