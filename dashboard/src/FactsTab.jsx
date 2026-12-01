import { createSignal, createMemo, createEffect, For, Show } from 'solid-js';

const FILTERS = ['all', 'rules', 'llm', 'errors'];
const GROUPS  = ['device', 'room', 'type'];

function relativeTime(date) {
  const sec = (Date.now() - date.getTime()) / 1000;
  if (sec < 60)    return `${Math.floor(sec)}s ago`;
  if (sec < 3600)  return `${Math.floor(sec / 60)}m ago`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}h ago`;
  return `${Math.floor(sec / 86400)}d ago`;
}

function countFor(facts, filter) {
  if (filter === 'all')    return facts.length;
  if (filter === 'llm')    return facts.filter(f => f.fact_type.startsWith('llm_')).length;
  if (filter === 'errors') return facts.filter(f => f.fact_type === 'ingestion_error').length;
  return facts.filter(f => !f.fact_type.startsWith('llm_') && f.fact_type !== 'ingestion_error').length;
}

export default function FactsTab({ facts, onDismiss, onBulkDismiss }) {
  const [filter,     setFilter]     = createSignal('all');
  const [groupBy,    setGroupBy]    = createSignal('device');
  const [selectMode, setSelectMode] = createSignal(false);
  const [selected,   setSelected]   = createSignal(new Set());

  const filtered = createMemo(() => {
    const f = filter(), all = facts();
    if (f === 'all')    return all;
    if (f === 'llm')    return all.filter(x => x.fact_type.startsWith('llm_'));
    if (f === 'errors') return all.filter(x => x.fact_type === 'ingestion_error');
    return all.filter(x => !x.fact_type.startsWith('llm_') && x.fact_type !== 'ingestion_error');
  });

  const groups = createMemo(() => {
    const by = groupBy();
    const map = new Map();
    filtered().forEach(f => {
      const key = by === 'device' ? (f.device_name || 'system')
                : by === 'room'   ? (f.room_name   || '— no room —')
                : f.fact_type;
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(f);
    });
    return [...map.entries()]
      .map(([key, items]) => ({ key, items: items.sort((a, b) => b.time - a.time) }));
  });

  const toggleSelect = (id) =>
    setSelected(prev => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });

  const selectGroup = (items) =>
    setSelected(prev => {
      const next = new Set(prev);
      const allIn = items.every(i => next.has(i.id));
      items.forEach(i => allIn ? next.delete(i.id) : next.add(i.id));
      return next;
    });

  const cancelSelect = () => { setSelectMode(false); setSelected(new Set()); };

  const dismissSelected = () => {
    onBulkDismiss([...selected()]);
    cancelSelect();
  };

  return (
    <div class="facts">
      <div class="facts__toolbar">
        <div class="seg">
          <For each={FILTERS}>{(f) => (
            <button
              class={`seg__btn${filter() === f ? ' is-active' : ''}`}
              onClick={() => setFilter(f)}
            >
              {f.toUpperCase()}
              <span class="seg__count">{countFor(facts(), f)}</span>
            </button>
          )}</For>
        </div>

        <div class="facts__group-by">
          <span class="label">Group by</span>
          <div class="seg seg--sm">
            <For each={GROUPS}>{(g) => (
              <button
                class={`seg__btn${groupBy() === g ? ' is-active' : ''}`}
                onClick={() => setGroupBy(g)}
              >{g}</button>
            )}</For>
          </div>
        </div>

        <div style={{ flex: 1 }} />

        <Show when={selectMode()} fallback={
          <button class="btn btn--ghost" onClick={() => setSelectMode(true)}>
            ▢ Select
          </button>
        }>
          <span class="facts__sel-count">{selected().size} selected</span>
          <button class="btn btn--ghost" onClick={cancelSelect}>Cancel</button>
          <button class="btn btn--danger" disabled={!selected().size} onClick={dismissSelected}>
            Dismiss {selected().size || ''}
          </button>
        </Show>
      </div>

      <div class="facts__groups">
        <Show when={groups().length > 0} fallback={
          <div class="empty">
            <div class="empty__glyph">◇</div>
            <div class="empty__title">All clear</div>
            <div class="empty__sub">No active facts match this filter.</div>
          </div>
        }>
          <For each={groups()}>{({ key, items }) => {
            const allSel  = () => items.every(i => selected().has(i.id));
            const someSel = () => !allSel() && items.some(i => selected().has(i.id));
            return (
              <section class="grp">
                <header class="grp__head">
                  <Show when={selectMode()}>
                    <Checkbox checked={allSel()} indeterminate={someSel()}
                              onChange={() => selectGroup(items)} />
                  </Show>
                  <h3 class="grp__title">{key}</h3>
                  <span class="grp__count">{items.length}</span>
                  <span class="grp__rule" />
                  <button class="link link--danger" onClick={() => onBulkDismiss(items.map(i => i.id))}>
                    Dismiss group
                  </button>
                </header>
                <div class="grp__items">
                  <For each={items}>{(fact) => (
                    <FactCard
                      fact={fact}
                      selectMode={selectMode()}
                      selected={selected().has(fact.id)}
                      onSelect={() => toggleSelect(fact.id)}
                      onDismiss={() => onDismiss(fact.id)}
                    />
                  )}</For>
                </div>
              </section>
            );
          }}</For>
        </Show>
      </div>
    </div>
  );
}

function Checkbox(props) {
  let ref;
  const setRef = (el) => { ref = el; };
  // `indeterminate` is a DOM property, not an attribute, so it has to be set
  // imperatively. createEffect (not createMemo) because this is a side effect
  // that needs the ref: effects run after DOM insertion, so the initial value
  // lands. A memo runs during creation, while ref is still undefined.
  createEffect(() => { if (ref) ref.indeterminate = !!props.indeterminate; });
  return (
    <label class="cbx">
      <input ref={setRef} type="checkbox" checked={!!props.checked}
             onChange={(e) => props.onChange(e)} />
      <span class="cbx__box" />
    </label>
  );
}

/* Props read through `props`, never destructured in the signature — see the
 * note in InsightsTab.jsx. Destructuring freezes Solid's compiled prop getters,
 * so `selectMode` and `selected` would only ever update when the 60s facts poll
 * re-created the card. */
function FactCard(props) {
  const fact  = () => props.fact;
  const isLLM = () => fact().fact_type.startsWith('llm_');
  const isErr = () => fact().fact_type === 'ingestion_error';
  return (
    <article
      class={`fact${props.selected ? ' is-selected' : ''}${isLLM() ? ' fact--llm' : ''}${isErr() ? ' fact--err' : ''}`}
      onClick={() => props.selectMode && props.onSelect()}
    >
      <div class="fact__indicator" />
      <Show when={props.selectMode}>
        <div class="fact__sel" onClick={(e) => { e.stopPropagation(); props.onSelect(); }}>
          <Checkbox checked={props.selected} indeterminate={false} onChange={() => {}} />
        </div>
      </Show>
      <div class="fact__body">
        <div class="fact__meta">
          <span class={`tag${isLLM() ? ' tag--llm' : isErr() ? ' tag--err' : ''}`}>
            {fact().fact_type}
          </span>
          <Show when={fact().device_type}><span class="fact__type">{fact().device_type}</span></Show>
          <Show when={fact().room_name}><span class="fact__room">▸ {fact().room_name}</span></Show>
          <span style={{ flex: 1 }} />
          <span class="fact__time">{relativeTime(fact().time)}</span>
        </div>
        <div class="fact__desc">{fact().description}</div>
      </div>
      <Show when={!props.selectMode}>
        <button class="fact__x" title="Dismiss" onClick={(e) => { e.stopPropagation(); props.onDismiss(); }}>×</button>
      </Show>
    </article>
  );
}