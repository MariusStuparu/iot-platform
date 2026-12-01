import { createSignal, createMemo, For, Show } from 'solid-js';
import { Dial, RangeSlider, Sparkline, BatteryBar, Compass } from './gauges';

// ── Gauge config by exterior device_type ─────────────────────────────
const EXTERIOR_CFG = {
  TEMP:  { unit: '°C',   range: [-10, 40],   optimal: [15, 25]     },
  BARO:  { unit: ' hPa', range: [980, 1040], optimal: [1005, 1020] },
  HUMID: { unit: '%',    range: [0, 100],    optimal: [40, 70]     },
  LUX:   { unit: ' lux', range: [0, 100000], optimal: [0, 100000]  },
  WIND:  { unit: ' m/s', range: [0, 30],     optimal: [0, 8]       },
  UV:    { unit: '',     range: [0, 11],     optimal: [0, 5]       },
};
const TEMP_CFG = { unit: '°C', range: [15, 30], optimal: [20, 24] };

const round1 = (v) => Math.round(v * 10) / 10;

// ── Group hourly rows by device → one display entry per device ────────
function groupByDevice(rows, extra = () => ({})) {
  const map = new Map();
  for (const row of rows) {
    if (!map.has(row.device_id)) map.set(row.device_id, { meta: row, rows: [] });
    map.get(row.device_id).rows.push(row);
  }
  return [...map.values()].map(({ meta, rows }) => {
    const sorted = [...rows].sort((a, b) => new Date(a.time) - new Date(b.time));
    return { ...meta, rows: sorted, ...extra(meta, sorted) };
  });
}

// ── Per-section data builders ─────────────────────────────────────────
function buildTemperature(rows) {
  return groupByDevice(rows, (_, sorted) => {
    const trend = sorted.map(r => r.avg_value ?? 0);
    return {
      avg_value: round1(trend.reduce((s, v) => s + v, 0) / trend.length),
      min_value: round1(Math.min(...sorted.map(r => r.min_value ?? Infinity))),
      max_value: round1(Math.max(...sorted.map(r => r.max_value ?? -Infinity))),
      sample_count: sorted.reduce((s, r) => s + (r.sample_count ?? 0), 0),
      trend,
    };
  });
}

function buildExterior(rows) {
  return groupByDevice(rows, (_, sorted) => {
    const trend = sorted.map(r => r.avg_value ?? 0);
    return {
      avg_value: round1(trend.reduce((s, v) => s + v, 0) / trend.length),
      min_value: round1(Math.min(...sorted.map(r => r.min_value ?? Infinity))),
      max_value: round1(Math.max(...sorted.map(r => r.max_value ?? -Infinity))),
      sample_count: sorted.reduce((s, r) => s + (r.sample_count ?? 0), 0),
      trend,
    };
  });
}

// Circular (vector) mean across the window — a plain average of bearings is
// wrong at the 0°/360° wrap. Each hour is a unit vector weighted by its count.
function buildWindDirection(rows) {
  return groupByDevice(rows, (_, sorted) => {
    let sx = 0, sy = 0, n = 0;
    for (const r of sorted) {
      const w   = r.sample_count ?? 1;
      const rad = ((r.avg_direction ?? 0) * Math.PI) / 180;
      sx += Math.cos(rad) * w;
      sy += Math.sin(rad) * w;
      n  += w;
    }
    const bearing = (Math.atan2(sy, sx) * 180 / Math.PI + 360) % 360;
    return { avg_direction: round1(bearing), sample_count: n };
  });
}

// Batteries come from ml-analyst's ml_forecast_battery facts, not from batteries_drain:
// its daily_drain is MAX − MIN *within* one day over a once-a-day poll, so it is 0 or a
// whole coarse step and level/drain swung between "999 days" and "9 days". Nothing is
// derived here. A device the aggregate knows but no forecast covers yet (ml-analyst not
// run today, or newly added) still shows its level, marked "no forecast yet".
function buildBatteries(forecastFacts, aggRows, devices) {
  const byId = new Map(devices.map(d => [d.device_id, d]));

  const latestLevel = new Map();
  for (const r of aggRows) {
    const prev = latestLevel.get(r.device_id);
    if (!prev || new Date(r.time) > new Date(prev.time)) latestLevel.set(r.device_id, r);
  }

  const forecasts = new Map();
  for (const f of forecastFacts) {  // newest first, as /facts orders them
    if (f.device_id != null && !forecasts.has(f.device_id)) forecasts.set(f.device_id, f.metadata ?? {});
  }

  const ids = new Set([...forecasts.keys(), ...latestLevel.keys()]);
  const items = [...ids].map(id => {
    const m   = forecasts.get(id);
    const agg = latestLevel.get(id);
    const dev = byId.get(id);
    return {
      device_id:      id,
      device_name:    dev?.device_name ?? agg?.device_name ?? `device ${id}`,
      room_name:      dev?.room_name ?? agg?.room_name ?? null,
      level:          Math.round(m?.level ?? agg?.avg_value ?? 0),
      has_forecast:   !!m,
      drain:          m?.drain_per_day ?? null,
      days_remaining: m?.days_remaining != null ? Math.round(m.days_remaining) : null,
      replace_by:     m?.replace_by ?? null,
      method:         m?.method ?? null,
    };
  });

  // Soonest replacement first; undated batteries after, lowest level first.
  return items.sort((a, b) =>
    (a.days_remaining == null) - (b.days_remaining == null)
    || (a.days_remaining ?? 0) - (b.days_remaining ?? 0)
    || a.level - b.level);
}

function buildPlugPower(rows) {
  return groupByDevice(rows, (_, sorted) => {
    const trend = sorted.map(r => r.avg_power ?? 0);
    return {
      avg_power:    round1(trend.reduce((s, v) => s + v, 0) / trend.length),
      min_power:    round1(Math.min(...sorted.map(r => r.min_power ?? Infinity))),
      max_power:    round1(Math.max(...sorted.map(r => r.max_power ?? 0))),
      sample_count: sorted.reduce((s, r) => s + (r.sample_count ?? 0), 0),
      trend,
    };
  });
}

function buildMotion(rows) {
  return groupByDevice(rows, (_, sorted) => {
    const trend    = sorted.map(r => r.sample_count ?? 0);
    const peakHour = trend.indexOf(Math.max(...trend, 0));
    return {
      sample_count: trend.reduce((s, v) => s + v, 0),
      peak_hour:    peakHour,
      trend,
    };
  });
}

function buildLights(rows) {
  return groupByDevice(rows, (_, sorted) => {
    const withBrightness = sorted.filter(r => r.avg_brightness != null);
    const trend = sorted.map(r => r.avg_brightness ?? 0);
    return {
      on_count:       sorted.reduce((s, r) => s + (r.on_count  ?? 0), 0),
      off_count:      sorted.reduce((s, r) => s + (r.off_count ?? 0), 0),
      avg_brightness: withBrightness.length
        ? round1(withBrightness.reduce((s, r) => s + r.avg_brightness, 0) / withBrightness.length)
        : 0,
      max_brightness: round1(Math.max(...sorted.map(r => r.max_brightness ?? 0))),
      sample_count:   sorted.reduce((s, r) => s + (r.sample_count ?? 0), 0),
      trend,
    };
  });
}

// ── Section shell (collapsible) ───────────────────────────────────────
function Section({ title, subtitle, view, children }) {
  const [open, setOpen] = createSignal(true);
  return (
    <section class="sec">
      <header class="sec__head" onClick={() => setOpen(o => !o)}>
        <span class="sec__caret">{open() ? '▾' : '▸'}</span>
        <div>
          <h2 class="sec__title">{title}</h2>
          <div class="sec__sub">{subtitle}</div>
        </div>
        <span class="sec__tag">{view}</span>
      </header>
      <Show when={open()}>{children}</Show>
    </section>
  );
}

function PanelHead({ title, sub }) {
  return (
    <div class="card__head">
      <div class="card__title-wrap">
        <div class="card__title" title={title}>{title}</div>
        <Show when={sub}><div class="card__sub">{sub}</div></Show>
      </div>
      <span class="card__menu">⋮</span>
    </div>
  );
}

// ── Metric cards ──────────────────────────────────────────────────────
function TempCard({ item }) {
  return (
    <div class="card">
      <PanelHead title={item.room_name ?? item.device_name} sub={item.device_name} />
      <div class="card__body">
        <RangeSlider value={item.avg_value} range={TEMP_CFG.range} optimal={TEMP_CFG.optimal}
                     min={item.min_value} max={item.max_value} unit={TEMP_CFG.unit} />
        <dl class="kv">
          <div><dt>min</dt><dd>{item.min_value}{TEMP_CFG.unit}</dd></div>
          <div><dt>max</dt><dd>{item.max_value}{TEMP_CFG.unit}</dd></div>
          <div><dt>n</dt><dd>{item.sample_count}</dd></div>
        </dl>
      </div>
    </div>
  );
}

function ExteriorCard({ item }) {
  const cfg = () => EXTERIOR_CFG[item.device_type] ?? { unit: '', range: [0, 100], optimal: [0, 100] };
  const useSlider = () => ['BARO', 'HUMID'].includes(item.device_type);
  const isWindDir = () => /wind\s*direction/i.test(item.device_name ?? '');
  return (
    <div class="card">
      <PanelHead title={item.device_name} sub={`${item.device_type ?? ''} · ${item.room_name ?? ''}`} />
      <div class="card__body">
        <Show when={isWindDir()} fallback={
          <Show when={useSlider()} fallback={
            <Dial value={item.avg_value} range={cfg().range} optimal={cfg().optimal} unit={cfg().unit} />
          }>
            <RangeSlider value={item.avg_value} range={cfg().range} optimal={cfg().optimal}
                         min={item.min_value} max={item.max_value} unit={cfg().unit} />
          </Show>
        }>
          <Compass value={item.avg_value} unit="°" />
        </Show>
        <dl class="kv">
          <div><dt>min</dt><dd>{item.min_value}{cfg().unit}</dd></div>
          <div><dt>max</dt><dd>{item.max_value}{cfg().unit}</dd></div>
          <div><dt>n</dt><dd>{item.sample_count}</dd></div>
        </dl>
      </div>
    </div>
  );
}

function BatteryCard({ item }) {
  const status = !item.has_forecast ? 'no forecast yet'
    : item.days_remaining == null ? 'no measurable drain'
    : item.days_remaining > 365 ? '> 1 year'
    : `~${item.days_remaining}d left`;
  return (
    <div class="card">
      <PanelHead title={item.device_name} sub={item.room_name} />
      <div class="card__body">
        <BatteryBar value={item.level} daysRemaining={item.days_remaining} label={status} />
        <dl class="kv">
          <div><dt>replace by</dt><dd>{item.replace_by ?? '—'}</dd></div>
          <div><dt>drain</dt><dd>{item.drain != null ? `${item.drain.toFixed(2)}%/d` : '—'}</dd></div>
          <Show when={item.method}>
            <div title="trend: whole battery, recency-weighted · recent: last 14 days (discharge knee)">
              <dt>fit</dt><dd>{item.method}</dd>
            </div>
          </Show>
        </dl>
      </div>
    </div>
  );
}

function PlugCard({ item }) {
  return (
    <div class="card">
      <PanelHead title={item.device_name} sub={item.room_name} />
      <div class="card__body">
        <Sparkline data={item.trend} value={Math.round(item.avg_power)} unit="W" color="var(--series-3)" />
        <dl class="kv">
          <div><dt>avg</dt><dd>{item.avg_power.toFixed(0)}W</dd></div>
          <div><dt>peak</dt><dd>{item.max_power.toFixed(0)}W</dd></div>
          <div><dt>idle</dt><dd>{item.min_power.toFixed(1)}W</dd></div>
        </dl>
      </div>
    </div>
  );
}

function MotionCard({ item }) {
  const max = () => Math.max(...item.trend, 1);
  return (
    <div class="card">
      <PanelHead title={item.room_name ?? item.device_name}
                 sub={`${item.device_name} · ${item.sample_count} events`} />
      <div class="card__body">
        <div class="bars">
          <For each={item.trend}>{(v, i) => (
            <div class="bars__bar"
                 style={{ height: `${(v / max()) * 100}%`, opacity: i() === item.peak_hour ? 1 : 0.65 }}
                 title={`${String(i()).padStart(2, '0')}:00 — ${Math.round(v)} events`} />
          )}</For>
        </div>
        <div class="bars__axis">
          <span>00</span><span>06</span><span>12</span><span>18</span><span>24</span>
        </div>
      </div>
    </div>
  );
}

function LightCard({ item }) {
  return (
    <div class="card">
      <PanelHead title={item.device_name} sub={item.room_name} />
      <div class="card__body">
        <RangeSlider value={Math.round(item.avg_brightness)} range={[0, 100]} optimal={[20, 75]}
                     min={0} max={Math.round(item.max_brightness)} unit="%" />
        <dl class="kv">
          <div><dt>on</dt><dd>{item.on_count}×</dd></div>
          <div><dt>off</dt><dd>{item.off_count}×</dd></div>
          <div><dt>peak</dt><dd>{item.max_brightness}%</dd></div>
        </dl>
      </div>
    </div>
  );
}

// ── Main MetricsTab ───────────────────────────────────────────────────
export default function MetricsTab({ aggregates, batteryForecasts, devices }) {
  const sections = createMemo(() => {
    const data = aggregates();
    if (!data) return null;

    const exterior = buildExterior(data.exterior ?? []);
    // Override the wind-direction card's value with the circular window mean,
    // so the compass reflects a correct bearing instead of a linear average.
    for (const w of buildWindDirection(data.wind_direction ?? [])) {
      const item = exterior.find(e => e.device_id === w.device_id);
      if (item) item.avg_value = w.avg_direction;
    }

    return {
      temperature: buildTemperature(data.temperature ?? []),
      exterior,
      batteries:   buildBatteries(batteryForecasts(), data.batteries ?? [], devices()),
      plug_power:  buildPlugPower(data.plug_power ?? []),
      motion:      buildMotion(data.motion ?? []),
      lights:      buildLights(data.lights ?? []),
    };
  });

  const isEmpty = () => {
    const s = sections();
    return s && Object.values(s).every(v => !v.length);
  };

  return (
    <div class="metrics">
      <Show when={sections()} fallback={<div class="loading">Loading metrics…</div>}>
        {(s) => (<>
          <Show when={s().exterior.length}>
            <Section title="Exterior sensors" subtitle="exterior_sensors · last 24h" view="exterior_sensors">
              <div class="grid grid--3">
                <For each={s().exterior}>{(item) => <ExteriorCard item={item} />}</For>
              </div>
            </Section>
          </Show>

          <Show when={s().temperature.length}>
            <Section title="Indoor temperature" subtitle="temp_hour_avg · last 24h" view="temp_hour_avg">
              <div class="grid grid--3">
                <For each={s().temperature}>{(item) => <TempCard item={item} />}</For>
              </div>
            </Section>
          </Show>

          <Show when={s().batteries.length}>
            <Section title="Batteries" subtitle="ml-analyst regression · replacement at 10%" view="ml_forecast_battery">
              <div class="grid grid--3">
                <For each={s().batteries}>{(item) => <BatteryCard item={item} />}</For>
              </div>
            </Section>
          </Show>

          <Show when={s().plug_power.length}>
            <Section title="Power" subtitle="plug_power_hourly · smart plug draw · last 24h" view="plug_power_hourly">
              <div class="grid grid--3">
                <For each={s().plug_power}>{(item) => <PlugCard item={item} />}</For>
              </div>
            </Section>
          </Show>

          <Show when={s().motion.length}>
            <Section title="Motion" subtitle="motion_hourly · events by hour · last 24h" view="motion_hourly">
              <div class="grid grid--2">
                <For each={s().motion}>{(item) => <MotionCard item={item} />}</For>
              </div>
            </Section>
          </Show>

          <Show when={s().lights.length}>
            <Section title="Lights" subtitle="hue_lights_hourly · avg brightness · last 24h" view="hue_lights_hourly">
              <div class="grid grid--2">
                <For each={s().lights}>{(item) => <LightCard item={item} />}</For>
              </div>
            </Section>
          </Show>

          <Show when={isEmpty()}>
            <div class="empty">
              <div class="empty__glyph">◈</div>
              <div class="empty__title">No aggregate data yet</div>
              <div class="empty__sub">
                Hourly aggregates appear once at least one full hour of readings has been recorded.
              </div>
            </div>
          </Show>
        </>)}
      </Show>
    </div>
  );
}