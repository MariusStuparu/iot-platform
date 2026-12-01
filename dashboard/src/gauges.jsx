const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

function zoneColor(v, [lo, hi], [optLo, optHi]) {
  if (v >= optLo && v <= optHi) return 'var(--ok)';
  const d = Math.max(optLo - v, v - optHi, 0);
  return d > (hi - lo) * 0.25 ? 'var(--bad)' : 'var(--warn)';
}

export function Dial({ value, range, optimal, unit }) {
  const [lo, hi] = range;
  const t = clamp((value - lo) / (hi - lo), 0, 1);
  const angle = -180 + t * 180;
  const r = 70, cx = 90, cy = 95;

  const polar = (deg) => {
    const a = (deg * Math.PI) / 180;
    return [cx + r * Math.cos(a), cy + r * Math.sin(a)];
  };
  const arc = (start, end, color) => {
    const [x1, y1] = polar(start);
    const [x2, y2] = polar(end);
    const large = end - start > 180 ? 1 : 0;
    return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
  };

  const optStartT = clamp((optimal[0] - lo) / (hi - lo), 0, 1);
  const optEndT   = clamp((optimal[1] - lo) / (hi - lo), 0, 1);
  const deg = (x) => -180 + x * 180;
  const color = zoneColor(value, range, optimal);
  const [nx, ny] = polar(angle);

  return (
    <div class="gauge gauge--dial">
      <svg viewBox="0 0 180 110" width="100%">
        <path d={arc(-180, 0,              )} stroke="var(--track)"  stroke-width="12" fill="none" stroke-linecap="butt" />
        <path d={arc(-180, deg(optStartT)  )} stroke="var(--bad)"   stroke-width="12" fill="none" stroke-linecap="butt" />
        <path d={arc(deg(optStartT), deg(optEndT))} stroke="var(--ok)" stroke-width="12" fill="none" stroke-linecap="butt" />
        <path d={arc(deg(optEndT), 0       )} stroke="var(--warn)"  stroke-width="12" fill="none" stroke-linecap="butt" />
        <line x1={cx} y1={cy} x2={nx.toFixed(2)} y2={ny.toFixed(2)} stroke="var(--text)" stroke-width="2" stroke-linecap="round" />
        <circle cx={cx} cy={cy} r="3" fill="var(--text)" />
      </svg>
      <div class="gauge__value">
        <span class="gauge__num" style={{ color }}>{value}</span>
        <span class="gauge__unit">{unit ?? ''}</span>
      </div>
    </div>
  );
}

const COMPASS_POINTS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
export const cardinal = (deg) =>
  COMPASS_POINTS[Math.round((((deg % 360) + 360) % 360) / 45) % 8];

// Full 360° compass for wind direction (bearing wind blows FROM, clockwise from North).
export function Compass({ value, unit = '°', color = 'var(--series-1)' }) {
  const cx = 90, cy = 90, r = 66;
  const bearing = (((value ?? 0) % 360) + 360) % 360;

  // 0° = North (up); rotate math-standard 0°=east origin up by 90°.
  const point = (deg, radius) => {
    const a = ((deg - 90) * Math.PI) / 180;
    return [cx + radius * Math.cos(a), cy + radius * Math.sin(a)];
  };
  const fmt = ([x, y]) => `${x.toFixed(2)} ${y.toFixed(2)}`;

  const tip   = point(bearing, r - 6);
  const tail  = point(bearing + 180, r - 34);
  const headL = point(bearing + 11, r - 22);
  const headR = point(bearing - 11, r - 22);

  return (
    <div class="gauge gauge--compass">
      <svg viewBox="0 0 180 180" width="100%">
        <circle cx={cx} cy={cy} r={r} fill="none" stroke="var(--track)" stroke-width="10" />
        {[0, 45, 90, 135, 180, 225, 270, 315].map((t) => {
          const [x1, y1] = point(t, r + 5);
          const [x2, y2] = point(t, r - 5);
          return (
            <line x1={x1.toFixed(2)} y1={y1.toFixed(2)} x2={x2.toFixed(2)} y2={y2.toFixed(2)}
                  stroke="var(--muted)" stroke-width={t % 90 === 0 ? 2 : 1} />
          );
        })}
        {[['N', 0], ['E', 90], ['S', 180], ['W', 270]].map(([lbl, deg]) => {
          const [lx, ly] = point(deg, r + 15);
          return (
            <text x={lx.toFixed(2)} y={ly.toFixed(2)} text-anchor="middle" dominant-baseline="central"
                  font-size="11" font-family="var(--mono)" fill="var(--muted)">{lbl}</text>
          );
        })}
        <line x1={fmt(tail).split(' ')[0]} y1={fmt(tail).split(' ')[1]}
              x2={fmt(tip).split(' ')[0]}  y2={fmt(tip).split(' ')[1]}
              stroke={color} stroke-width="3" stroke-linecap="round" />
        <polygon points={`${fmt(tip)} ${fmt(headL)} ${fmt(headR)}`} fill={color} />
        <circle cx={cx} cy={cy} r="3.5" fill="var(--text)" />
      </svg>
      <div class="gauge__value">
        <span class="gauge__num" style={{ color }}>{Math.round(bearing)}</span>
        <span class="gauge__unit">{unit} · {cardinal(bearing)}</span>
      </div>
    </div>
  );
}

export function RangeSlider({ value, range, optimal, min, max, unit }) {
  const [lo, hi] = range;
  const pct = (v) => clamp((v - lo) / (hi - lo), 0, 1) * 100;
  const optStart = pct(optimal[0]);
  const optEnd   = pct(optimal[1]);
  const t        = pct(value);
  const minT     = min != null ? pct(min) : null;
  const maxT     = max != null ? pct(max) : null;
  const color    = zoneColor(value, range, optimal);

  return (
    <div class="gauge gauge--slider">
      <div class="slider__track">
        <div class="slider__zone slider__zone--bad" style={{ left: 0, width: `${optStart}%` }} />
        <div class="slider__zone slider__zone--ok"  style={{ left: `${optStart}%`, width: `${optEnd - optStart}%` }} />
        <div class="slider__zone slider__zone--bad" style={{ left: `${optEnd}%`, right: 0 }} />
        {minT != null && maxT != null && (
          <div class="slider__range" style={{ left: `${minT}%`, width: `${maxT - minT}%` }} />
        )}
        <div class="slider__pointer" style={{ left: `${t}%`, background: color }} />
      </div>
      <div class="slider__scale">
        <span>{lo}</span>
        <span class="slider__current" style={{ color }}>{value}{unit ?? ''}</span>
        <span>{hi}</span>
      </div>
    </div>
  );
}

export function Sparkline({ data, value, unit, color = 'var(--series-1)', height = 48 }) {
  if (!data?.length) return null;
  const min = Math.min(...data), max = Math.max(...data);
  const span = max - min || 1;
  const w = 240, h = height;
  const pts = data.map((v, i) => [
    (i / (data.length - 1)) * w,
    h - ((v - min) / span) * (h - 4) - 2,
  ]);
  const path = pts.map(([x, y], i) => `${i ? 'L' : 'M'} ${x.toFixed(1)} ${y.toFixed(1)}`).join(' ');
  const area = `${path} L ${w} ${h} L 0 ${h} Z`;
  const [lx, ly] = pts[pts.length - 1];

  return (
    <div class="gauge gauge--spark">
      <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" width="100%" height={h}>
        <path d={area} fill={color} fill-opacity="0.18" />
        <path d={path} stroke={color} stroke-width="1.5" fill="none" />
        <circle cx={lx.toFixed(1)} cy={ly.toFixed(1)} r="2.5" fill={color} />
      </svg>
      {value != null && (
        <div class="spark__value">
          <span class="spark__num">{value}</span>
          <span class="spark__unit">{unit ?? ''}</span>
        </div>
      )}
    </div>
  );
}

// daysRemaining is null when there is no forecast or no measurable drain — never urgent.
export function BatteryBar({ value, daysRemaining, label }) {
  const color   = value < 25 ? 'var(--bad)' : value < 50 ? 'var(--warn)' : 'var(--ok)';
  const urgency = daysRemaining == null ? 'var(--muted)'
    : daysRemaining < 14 ? 'var(--bad)' : daysRemaining < 45 ? 'var(--warn)' : 'var(--muted)';
  return (
    <div class="batbar">
      <div class="batbar__track">
        <div class="batbar__fill" style={{ width: `${value}%`, background: color }} />
      </div>
      <div class="batbar__row">
        <span class="batbar__pct" style={{ color }}>{value}%</span>
        <span style={{ color: urgency, 'font-size': '10.5px' }}>{label ?? `~${daysRemaining}d left`}</span>
      </div>
    </div>
  );
}