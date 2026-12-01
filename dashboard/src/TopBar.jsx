export default function TopBar({ health, factsCount, deviceCount }) {
  const online  = () => health()?.status === 'healthy';
  const degraded = () => health() && !online();
  const dotClass = () =>
    !health()    ? 'status__dot' :
    degraded()   ? 'status__dot--warn' :
    online()     ? 'status__dot' :
                   'status__dot--bad';

  const statusText = () => {
    if (!health()) return 'CONNECTING…';
    const h = health();
    const db   = h.database    === 'ok' ? 'DB OK'   : 'DB ERR';
    const mqtt = h.mqtt_broker === 'ok' ? 'MQTT OK' : 'MQTT ERR';
    return `${db} · ${mqtt}`;
  };

  return (
    <header class="topbar">
      <div class="brand">
        <div class="brand__mark">◆</div>
        <div class="brand__name">
          <strong>iot-sensor-platform</strong>
          <span> · dashboard</span>
        </div>
      </div>

      <div class="topbar__sep" />

      <div class="status">
        <span class={`status__dot ${dotClass()}`} />
        {statusText()}
      </div>

      <div class="stats">
        <div class="stats__cell">
          <span class="stats__label">Facts · 24h</span>
          <span class="stats__val">{factsCount() ?? '—'}</span>
        </div>
        <div class="stats__cell">
          <span class="stats__label">Devices</span>
          <span class="stats__val">{deviceCount() ?? '—'}</span>
        </div>
      </div>
    </header>
  );
}