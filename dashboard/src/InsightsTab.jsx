import { createSignal, createMemo, For, Show } from 'solid-js';
import { INSIGHT_WINDOW_DAYS } from './api';

function shortModel(model) {
  if (!model) return 'unknown';
  return model.replace(/\.gguf$/, '');
}

function dayKey(d) {
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
}

function dayLabel(d) {
  const now = new Date();
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  if (dayKey(d) === dayKey(now))       return 'Today';
  if (dayKey(d) === dayKey(yesterday)) return 'Yesterday';
  return d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
}

function clockTime(d) {
  return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
}

/* Summarises how the shadow run differs from the stored insight. The A/B test
 * exists to answer "is the local model good enough?", so the panel leads with
 * the signals that bear on that: relative verbosity and generation latency. */
function compareStats(insight) {
  const s = insight.shadow;
  if (!s) return [];
  const stats = [];

  const localLen = insight.description.length;
  const shadowLen = s.output.length;
  if (localLen > 0 && shadowLen > 0) {
    const ratio = shadowLen / localLen;
    const pct = Math.round(Math.abs(ratio - 1) * 100);
    stats.push(
      pct < 10 ? 'similar length'
      : ratio > 1 ? `${pct}% longer`
      : `${pct}% shorter`,
    );
  }
  if (s.latencyMs != null) stats.push(`${(s.latencyMs / 1000).toFixed(1)}s`);
  if (s.outputTokens != null) stats.push(`${s.outputTokens} tok out`);
  return stats;
}

export default function InsightsTab({ insights }) {
  const [filter,   setFilter]   = createSignal('all');
  const [expanded, setExpanded] = createSignal(new Set());

  // Chips follow whatever llm_* types are actually present, so a new analysis
  // type added in llm-analyst shows up here without a dashboard change.
  const kinds = createMemo(() => {
    const seen = new Map();
    insights().forEach(i => seen.set(i.kind, (seen.get(i.kind) ?? 0) + 1));
    return [...seen.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  });

  const filtered = createMemo(() => {
    const f = filter();
    return f === 'all' ? insights() : insights().filter(i => i.kind === f);
  });

  const days = createMemo(() => {
    const map = new Map();
    [...filtered()]
      .sort((a, b) => b.time - a.time)
      .forEach(i => {
        const key = dayKey(i.time);
        if (!map.has(key)) map.set(key, { label: dayLabel(i.time), items: [] });
        map.get(key).items.push(i);
      });
    return [...map.values()];
  });

  const toggle = (id) =>
    setExpanded(prev => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  return (
    <div class="insights">
      <div class="facts__toolbar">
        <div class="seg">
          <button
            class={`seg__btn${filter() === 'all' ? ' is-active' : ''}`}
            onClick={() => setFilter('all')}
          >
            ALL<span class="seg__count">{insights().length}</span>
          </button>
          <For each={kinds()}>{([kind, count]) => (
            <button
              class={`seg__btn${filter() === kind ? ' is-active' : ''}`}
              onClick={() => setFilter(kind)}
            >
              {kind.replace(/_/g, ' ').toUpperCase()}
              <span class="seg__count">{count}</span>
            </button>
          )}</For>
        </div>

        <div style={{ flex: 1 }} />
        <span class="label">last {INSIGHT_WINDOW_DAYS} days</span>
      </div>

      <div class="facts__groups">
        <Show when={days().length > 0} fallback={
          <div class="empty">
            <div class="empty__glyph">◇</div>
            <div class="empty__title">No insights</div>
            <div class="empty__sub">
              Nothing generated in the last {INSIGHT_WINDOW_DAYS} days for this filter.
            </div>
          </div>
        }>
          <For each={days()}>{({ label, items }) => (
            <section class="grp">
              <header class="grp__head">
                <h3 class="grp__title">{label}</h3>
                <span class="grp__count">{items.length}</span>
                <span class="grp__rule" />
              </header>
              <div class="grp__items">
                <For each={items}>{(insight) => (
                  <InsightCard
                    insight={insight}
                    expanded={expanded().has(insight.id)}
                    onToggle={() => toggle(insight.id)}
                  />
                )}</For>
              </div>
            </section>
          )}</For>
        </Show>
      </div>
    </div>
  );
}

/* Props are read through `props`, never destructured in the signature. Solid
 * compiles dynamic JSX props to getters; destructuring calls each getter once
 * at creation and freezes the value, so `expanded` would only ever change when
 * the 60s insights poll re-created this card. */
function InsightCard(props) {
  const insight = () => props.insight;
  const shadow  = () => props.insight.shadow;

  return (
    <article class="insight">
      <div class="insight__indicator" />
      <div class="fact__body">
        <div class="fact__meta">
          <span class="tag tag--llm">{insight().fact_type}</span>
          <Show when={insight().room_name}>
            <span class="fact__room">▸ {insight().room_name}</span>
          </Show>
          <span style={{ flex: 1 }} />
          <span class="fact__time">{clockTime(insight().time)}</span>
        </div>

        <div class="insight__by">
          <span class={`badge badge--${insight().provider ?? 'unknown'}`}>
            ⬢ {insight().provider ?? 'unknown'}
          </span>
          <span class="insight__model">{shortModel(insight().model)}</span>
        </div>

        <div class="fact__desc">{insight().description}</div>

        <Show when={shadow()} fallback={
          <div class="compare__none">No shadow run recorded for this insight.</div>
        }>
          <button class="compare__toggle" onClick={() => props.onToggle()}>
            <span class="compare__caret">{props.expanded ? '▾' : '▸'}</span>
            Compare with {shortModel(shadow().model)}
            <For each={compareStats(insight())}>{(s) => (
              <span class="compare__stat">{s}</span>
            )}</For>
          </button>

          <Show when={props.expanded}>
            <div class="compare">
              <div class="compare__head">
                <span class="badge badge--claude">⬢ {shadow().provider}</span>
                <span class="insight__model">{shortModel(shadow().model)}</span>
              </div>
              <Show
                when={!shadow().isNoInsight}
                fallback={
                  <div class="compare__none">
                    Returned NO_INSIGHT — it judged this data unremarkable.
                  </div>
                }
              >
                <div class="fact__desc">{shadow().output}</div>
              </Show>
            </div>
          </Show>
        </Show>
      </div>
    </article>
  );
}
