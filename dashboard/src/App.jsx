import { createSignal, createResource, createMemo, onCleanup, Show } from 'solid-js';
import TopBar from './TopBar';
import FactsTab from './FactsTab';
import InsightsTab from './InsightsTab';
import MetricsTab from './MetricsTab';
import {
  fetchHealth, fetchDevices, fetchFacts, fetchInsights, fetchAggregates, fetchBatteryForecasts,
  normalizeFact, normalizeInsight,
} from './api';

const POLL_HEALTH     = 30_000;   // 30 s
const POLL_FACTS      = 60_000;   // 1 min
const POLL_AGGREGATES = 300_000;  // 5 min

function usePoll(fetcher, interval) {
  const [tick, setTick] = createSignal(0);
  const timer = setInterval(() => setTick(t => t + 1), interval);
  onCleanup(() => clearInterval(timer));
  return createResource(tick, fetcher);
}

/* Reading `resource.latest` on a failed resource RETHROWS the fetch error into
 * whatever computation touched it. In Solid that throw escapes the reactive
 * update and tears down the graph: the error banner never renders and every
 * later click is dead. There is no ErrorBoundary here, so one failing poll
 * takes the whole dashboard with it.
 *
 * Reading through this helper turns a failed poll into a value, leaving the
 * banners as the single place errors are surfaced. `.error` never throws, so
 * checking it first is safe in every resource state. */
function settled(resource, fallback) {
  return () => (resource.error ? fallback : resource.latest ?? fallback);
}

export default function App() {
  const [tab, setTab] = createSignal('insights');

  const [healthRaw]     = usePoll(fetchHealth,     POLL_HEALTH);
  const [devicesRaw]    = usePoll(fetchDevices,    POLL_AGGREGATES);
  const [factsRaw]      = usePoll(fetchFacts,      POLL_FACTS);
  const [insightsRaw]   = usePoll(fetchInsights,   POLL_FACTS);
  const [aggregatesRaw] = usePoll(fetchAggregates, POLL_AGGREGATES);
  const [batteryRaw]    = usePoll(fetchBatteryForecasts, POLL_AGGREGATES);

  const health     = settled(healthRaw,     null);
  const devices    = settled(devicesRaw,    []);
  const aggregates = settled(aggregatesRaw, []);
  const batteryForecasts = settled(batteryRaw, []);
  const factsList  = settled(factsRaw,      []);
  const insightList = settled(insightsRaw,  []);

  // Normalize + client-side dismiss list
  const [dismissed, setDismissed] = createSignal(new Set());
  const facts = createMemo(() => {
    const disc = dismissed();
    return factsList().map(normalizeFact).filter(f => !disc.has(f.id));
  });

  const insights = createMemo(() => insightList().map(normalizeInsight));

  const dismiss     = (id)  => setDismissed(prev => new Set([...prev, id]));
  const dismissMany = (ids) => setDismissed(prev => new Set([...prev, ...ids]));

  const factsError    = () => factsRaw.error;
  const insightsError = () => insightsRaw.error;
  const aggError      = () => aggregatesRaw.error;

  return (
    <div class="app">
      <TopBar
        health={health}
        factsCount={() => facts().length}
        deviceCount={() => devices().length || null}
      />

      <nav class="tabs">
        <button class={`tab${tab() === 'insights' ? ' is-active' : ''}`} onClick={() => setTab('insights')}>
          Insights
          <span class="tab__count">{insights().length}</span>
        </button>
        <button class={`tab${tab() === 'metrics' ? ' is-active' : ''}`} onClick={() => setTab('metrics')}>
          Metrics
          <span class="tab__count">{aggregates().length ? `${aggregates().length} rows` : '…'}</span>
        </button>
        <button class={`tab${tab() === 'facts' ? ' is-active' : ''}`} onClick={() => setTab('facts')}>
          Facts feed
          <span class="tab__count">{facts().length}</span>
        </button>
      </nav>

      <Show when={factsError() && tab() === 'facts'}>
        <div class="error-banner">Facts: {String(factsError())}</div>
      </Show>
      <Show when={insightsError() && tab() === 'insights'}>
        <div class="error-banner">Insights: {String(insightsError())}</div>
      </Show>
      <Show when={aggError() && tab() === 'metrics'}>
        <div class="error-banner">Aggregates: {String(aggError())}</div>
      </Show>
      <Show when={batteryRaw.error && tab() === 'metrics'}>
        <div class="error-banner">Battery forecasts: {String(batteryRaw.error)}</div>
      </Show>

      <Show when={tab() === 'facts'}>
        <FactsTab facts={facts} onDismiss={dismiss} onBulkDismiss={dismissMany} />
      </Show>
      <Show when={tab() === 'insights'}>
        <InsightsTab insights={insights} />
      </Show>
      <Show when={tab() === 'metrics'}>
        <MetricsTab aggregates={aggregates} batteryForecasts={batteryForecasts} devices={devices} />
      </Show>
    </div>
  );
}