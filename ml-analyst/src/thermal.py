"""Per-room thermal assessment: passive overnight cooling rate, heating demand, and openings.

Why this is computed and not asked of the LLM: llm-analyst's old room_thermal prompt got one
24h avg/min/max per sensor and was asked "how closely does the room track outdoors" and
"do door/window events correlate". Neither is answerable from three numbers, the events
were never in the input, and heating keeps a room steady regardless of its walls. It said
NO_INSIGHT 396 times out of 401, and the 5 insights it stored reasoned backwards ("indoor
warmer than outdoor → poor insulation"). Here the numbers are computed; the LLM only
narrates what got flagged.

Model: Newton cooling, dT_in/dt = −k · (T_in − T_out). k (1/h) is how fast a room loses its
excess heat with nothing interfering, so it is only measured on *clean* steps — no Tado
heating, no A/C, no door/window open (each plus a TAIL after it ends, while the room settles)
— inside the local NIGHT window, when there is no sun and little activity. It is the ratio
of the total indoor drop to the integrated indoor-outdoor difference, which is robust to the
0.1°C quantization of change-only sensors in a way a per-step slope fit is not. Internal gains
(sleepers, fridge, neighbours) bias k low, so it is compared only with the room's own history,
never across rooms or against a physical constant.

All series are change-only in sensor_readings, so they are sampled by last-observation-
carried-forward on a fixed STEP grid — time-weighted. Averaging the raw rows weights each
value by how often it was *reported*, which is how the fridge once read as 95% duty.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np

STEP = timedelta(minutes=10)
STEP_H = STEP.total_seconds() / 3600
NIGHT_START = time(0, 0)  # local
NIGHT_END = time(6, 0)  # local; also where the 24h event/demand window ends
TAIL = timedelta(minutes=30)  # settle time after heating, A/C or an opening ends

MIN_CLEAN_HOURS = 3.0
MIN_DELTA_T = 4.0  # °C mean indoor-outdoor difference; below it the drop is mostly noise

BASELINE_NIGHTS = 14
MIN_BASELINE = 5
MAD_FACTOR = 3.0
MIN_RELATIVE_RISE = 1.0  # a flag needs k > median · (1 + this) at least, even when MAD ≈ 0
# A flat in a block loses ~0.2-0.3°C over a quiet night, i.e. 2-3 steps of a 0.1°C sensor, so
# one quantum either way moves k by a third. A flag also needs the drop to be this big.
MIN_FLAG_DROP = 0.5
# When this share of rooms flags on the same night (and at least HOUSE_WIDE_MIN_ROOMS do),
# the cause is the weather — wind, a sharp outdoor fall — not something in one room. The
# 30-night backtest (2026-09-15 → 10-14) had every room flag on 10-10.
HOUSE_WIDE_SHARE = 0.5
HOUSE_WIDE_MIN_ROOMS = 3

MIN_OPENING_WHILE_HEATING_MIN = 5.0  # a door walked through while heating is not news
LONG_OPENING_MIN = 15.0
LONG_OPENING_DELTA_T = 5.0
# A balcony door left open on a mild evening is not a loss worth reporting; the backtest
# had one nearly every day in late September. Only count it when it is actually cold.
LONG_OPENING_MAX_OUTDOOR = 10.0
MIN_CONFLICT_MIN = 10.0

MIN_DEGREE_HOURS = 10.0
DEMAND_RISE = 1.5
TADO_OFF_SETPOINT = 5.5  # Tado parks a zone that is off at 5°C (frost protection)

Point = tuple[datetime, float]
Flag = tuple[datetime, bool]


@dataclass(frozen=True, slots=True)
class AcInterval:
    start: datetime
    end: datetime
    mode: str  # midea-bridge mode_name: cool / heat / auto / dry / fan_only


@dataclass(frozen=True, slots=True)
class RoomInputs:
    """Everything known about one room. Every series is change-only, ascending, and should
    include the last value before the window so the carry-forward has a starting state."""

    room_name: str
    temps: list[list[Point]]  # one series per indoor TEMP device
    outdoor: list[Point]
    openings: dict[str, list[Flag]] = field(default_factory=dict)  # DOOR / WINDOW, by name
    heating: list[Point] = field(default_factory=list)  # Tado 0/1; empty = no Tado zone
    target_temp: list[Point] = field(default_factory=list)
    tado_window: list[Flag] = field(default_factory=list)
    ac: list[AcInterval] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ThermalAssessment:
    room_name: str
    issued_for: date
    status: str  # "ok" | "insufficient" | "no_data"
    reason: str | None
    k_per_h: float | None
    clean_hours: float
    mean_delta_t: float | None
    drop_c: float | None  # total indoor fall over the clean steps
    k_baseline: float | None
    baseline_nights: int
    heating_hours: float | None
    degree_hours: float | None
    demand_index: float | None
    demand_baseline: float | None
    flags: list[str]
    events: list[dict]
    house_wide: bool = False  # cooling_faster was dropped as a whole-house (weather) effect

    @property
    def tau_h(self) -> float | None:
        return 1 / self.k_per_h if self.k_per_h and self.k_per_h > 0 else None

    @property
    def notable(self) -> bool:
        return bool(self.flags or self.events)

    def to_metadata(self) -> dict:
        def r(v: float | None, n: int) -> float | None:
            return round(v, n) if v is not None else None

        return {
            "issued_for": self.issued_for.isoformat(),
            "room_name": self.room_name,
            "status": self.status,
            "reason": self.reason,
            "k_per_h": r(self.k_per_h, 4),
            "tau_h": r(self.tau_h, 1),
            "clean_hours": round(self.clean_hours, 2),
            "mean_delta_t": r(self.mean_delta_t, 2),
            "drop_c": r(self.drop_c, 2),
            "k_baseline": r(self.k_baseline, 4),
            "baseline_nights": self.baseline_nights,
            "heating_hours": r(self.heating_hours, 2),
            "degree_hours": r(self.degree_hours, 1),
            "demand_index": r(self.demand_index, 4),
            "demand_baseline": r(self.demand_baseline, 4),
            "flags": self.flags,
            "house_wide": self.house_wide,
            "events": self.events,
        }


# ── windows ─────────────────────────────────────────────────────────────────


def night_window(issued_for: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """Local NIGHT_START–NIGHT_END on `issued_for`, as aware datetimes."""
    return (
        datetime.combine(issued_for, NIGHT_START, tzinfo=tz),
        datetime.combine(issued_for, NIGHT_END, tzinfo=tz),
    )


def day_window(issued_for: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """The 24h ending at NIGHT_END on `issued_for` — the span events and demand cover."""
    end = datetime.combine(issued_for, NIGHT_END, tzinfo=tz)
    return end - timedelta(hours=24), end


# ── sampling ────────────────────────────────────────────────────────────────


def grid(start: datetime, end: datetime) -> list[datetime]:
    n = int((end - start) / STEP)
    return [start + i * STEP for i in range(n)]


def sample(points: list[Point] | list[Flag], times: list[datetime]) -> np.ndarray:
    """Value in force at each grid time (last observation at or before it); NaN before the first."""
    out = np.full(len(times), np.nan)
    j = -1
    for i, t in enumerate(times):
        while j + 1 < len(points) and points[j + 1][0] <= t:
            j += 1
        if j >= 0:
            out[i] = float(points[j][1])
    return out


def _on(values: np.ndarray) -> np.ndarray:
    return np.nan_to_num(values, nan=0.0) > 0.5


def _dilate(mask: np.ndarray, steps: int) -> np.ndarray:
    """Extend every True run forward by `steps` grid points (the settle TAIL)."""
    out = mask.copy()
    for s in range(1, steps + 1):
        out[s:] |= mask[:-s]
    return out


def _interval_mask(intervals: list[tuple[datetime, datetime]], times: list[datetime]) -> np.ndarray:
    mask = np.zeros(len(times), dtype=bool)
    for start, end in intervals:
        for i, t in enumerate(times):
            if start <= t < end:
                mask[i] = True
    return mask


def flag_intervals(points: list[Flag], start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """True-runs of a change-only boolean series, clipped to [start, end)."""
    runs: list[tuple[datetime, datetime]] = []
    opened: datetime | None = None
    for t, state in points:
        if state and opened is None:
            opened = t
        elif not state and opened is not None:
            runs.append((opened, t))
            opened = None
    if opened is not None:
        runs.append((opened, end))
    return [(max(s, start), min(e, end)) for s, e in runs if e > start and s < end]


def ac_intervals(events: list[tuple[datetime, str, str]], end: datetime) -> list[AcInterval]:
    """Pair midea-bridge facts (time, fact_type, mode_name) into running intervals.

    A start with no stop runs until `end`. A settings change while running switches the
    mode from that moment, so a cool→heat change mid-session is not misattributed.
    """
    out: list[AcInterval] = []
    since: datetime | None = None
    mode = ""
    for t, fact_type, mode_name in events:
        if fact_type == "ac_started":
            if since is None:
                since, mode = t, mode_name
        elif fact_type == "ac_settings_changed" and since is not None and mode_name != mode:
            out.append(AcInterval(since, t, mode))
            since, mode = t, mode_name
        elif fact_type == "ac_stopped" and since is not None:
            out.append(AcInterval(since, t, mode))
            since = None
    if since is not None and since < end:
        out.append(AcInterval(since, end, mode))
    return out


def _runs(mask: np.ndarray, times: list[datetime]) -> list[tuple[datetime, datetime]]:
    runs: list[tuple[datetime, datetime]] = []
    i = 0
    while i < len(mask):
        if mask[i]:
            j = i
            while j + 1 < len(mask) and mask[j + 1]:
                j += 1
            runs.append((times[i], times[j] + STEP))
            i = j + 1
        else:
            i += 1
    return runs


# ── assessment ──────────────────────────────────────────────────────────────


def _indoor(temps: list[list[Point]], times: list[datetime]) -> np.ndarray:
    if not temps:
        return np.full(len(times), np.nan)
    stack = np.vstack([sample(s, times) for s in temps])
    out = np.full(len(times), np.nan)
    have = ~np.all(np.isnan(stack), axis=0)
    out[have] = np.nanmedian(stack[:, have], axis=0)
    return out


def _median_mad(values: list[float]) -> tuple[float, float]:
    med = statistics.median(values)
    return med, statistics.median(abs(v - med) for v in values)


def assess_room(
    inputs: RoomInputs,
    issued_for: date,
    tz: ZoneInfo,
    history: list[dict],
) -> ThermalAssessment:
    """`history` is earlier ml_thermal_room metadata for this room, any order."""
    day_start, day_end = day_window(issued_for, tz)
    night_start, _ = night_window(issued_for, tz)
    times = grid(day_start, day_end)
    t_arr = np.array([t.timestamp() for t in times])
    tail = int(TAIL / STEP)

    tin = _indoor(inputs.temps, times)
    tout = sample(inputs.outdoor, times)
    heat = _on(sample(inputs.heating, times))
    ac_on = _interval_mask([(a.start, a.end) for a in inputs.ac], times)
    ac_heat = _interval_mask([(a.start, a.end) for a in inputs.ac if a.mode == "heat"], times)
    ac_cool = _interval_mask([(a.start, a.end) for a in inputs.ac if a.mode == "cool"], times)
    opening = np.zeros(len(times), dtype=bool)
    for series in [*inputs.openings.values(), inputs.tado_window]:
        opening |= _on(sample(series, times))

    # ── overnight cooling rate ──
    clean = ~_dilate(heat | ac_on | opening, tail) & np.isfinite(tin) & np.isfinite(tout)
    night = t_arr >= night_start.timestamp()
    idx = [i for i in range(len(times) - 1) if night[i] and clean[i] and clean[i + 1]]
    clean_hours = len(idx) * STEP_H

    k: float | None = None
    mean_dt: float | None = None
    total_drop: float | None = None
    status, reason = "ok", None
    if not np.isfinite(tin[night]).any() or not np.isfinite(tout[night]).any():
        status, reason = "no_data", "no indoor or outdoor temperature overnight"
    elif clean_hours < MIN_CLEAN_HOURS:
        status, reason = "insufficient", f"only {clean_hours:.1f} h undisturbed overnight"
    else:
        i = np.array(idx)
        drop = tin[i + 1] - tin[i]
        dt = (tin[i] + tin[i + 1]) / 2 - (tout[i] + tout[i + 1]) / 2
        mean_dt = float(dt.mean())
        total_drop = float(-drop.sum())
        if mean_dt < MIN_DELTA_T:
            status, reason = "insufficient", f"indoor only {mean_dt:.1f}°C above outdoors"
        else:
            k = float(-drop.sum() / (dt.sum() * STEP_H))

    flags: list[str] = []
    recent = sorted(history, key=lambda h: h.get("issued_for", ""), reverse=True)
    ks = [
        h["k_per_h"]
        for h in recent
        if h.get("status") == "ok" and h.get("k_per_h") is not None and h["k_per_h"] > 0
    ][:BASELINE_NIGHTS]
    k_base = None
    if len(ks) >= MIN_BASELINE:
        k_base, mad = _median_mad(ks)
        rise = max(MAD_FACTOR * mad, MIN_RELATIVE_RISE * k_base)
        if k is not None and k > k_base + rise and (total_drop or 0) >= MIN_FLAG_DROP:
            flags.append("cooling_faster")

    # ── heating demand ──
    heating_hours = degree_hours = demand = demand_base = None
    if inputs.heating:
        heating_hours = float(heat.sum() * STEP_H)
        target = sample(inputs.target_temp, times)
        valid = np.isfinite(target) & np.isfinite(tout) & (target > TADO_OFF_SETPOINT)
        degree_hours = float(np.clip(target[valid] - tout[valid], 0, None).sum() * STEP_H)
        if degree_hours >= MIN_DEGREE_HOURS:
            demand = heating_hours / degree_hours
        demands = [h["demand_index"] for h in recent if h.get("demand_index")][:BASELINE_NIGHTS]
        if len(demands) >= MIN_BASELINE:
            demand_base = statistics.median(demands)
            if demand is not None and demand > DEMAND_RISE * demand_base:
                flags.append("heating_demand_up")

    # ── events ──
    events: list[dict] = []
    heat_active = heat | ac_heat
    delta = tin - tout

    def _at(start: datetime, end: datetime) -> np.ndarray:
        sel = (t_arr >= start.timestamp()) & (t_arr < end.timestamp())
        if not sel.any():  # shorter than one STEP: use the grid point it falls in
            sel = np.zeros(len(times), dtype=bool)
            sel[max(0, min(len(times) - 1, int((start - day_start) / STEP)))] = True
        return sel

    def _event(kind: str, device: str, start: datetime, end: datetime) -> dict:
        sel = _at(start, end)
        after = _at(start, end + TAIL)
        start_t = tin[sel][0] if np.isfinite(tin[sel][0]) else None
        low = np.nanmin(tin[after]) if np.isfinite(tin[after]).any() else None
        dts = delta[sel][np.isfinite(delta[sel])]
        return {
            "type": kind,
            "device": device,
            "start": start.astimezone(tz).isoformat(timespec="minutes"),
            "minutes": round((end - start).total_seconds() / 60, 1),
            "temp_drop": round(start_t - low, 2) if start_t is not None and low is not None else None,
            "mean_delta_t": round(float(dts.mean()), 1) if dts.size else None,
        }

    for device, series in inputs.openings.items():
        for start, end in flag_intervals(series, day_start, day_end):
            minutes = (end - start).total_seconds() / 60
            sel = _at(start, end)
            dts = delta[sel][np.isfinite(delta[sel])]
            outs = tout[sel][np.isfinite(tout[sel])]
            cold = (
                dts.size > 0
                and dts.mean() >= LONG_OPENING_DELTA_T
                and outs.size > 0
                and outs.mean() <= LONG_OPENING_MAX_OUTDOOR
            )
            if heat_active[sel].any() and minutes >= MIN_OPENING_WHILE_HEATING_MIN:
                events.append(_event("opening_while_heating", device, start, end))
            elif minutes >= LONG_OPENING_MIN and cold:
                events.append(_event("long_opening", device, start, end))

    for start, end in flag_intervals(inputs.tado_window, day_start, day_end):
        events.append(_event("tado_window_open", "Tado", start, end))

    for start, end in _runs(ac_cool & heat, times):
        if (end - start).total_seconds() / 60 >= MIN_CONFLICT_MIN:
            events.append(_event("ac_heating_conflict", "Midea A/C", start, end))

    events.sort(key=lambda e: e["start"])

    return ThermalAssessment(
        room_name=inputs.room_name,
        issued_for=issued_for,
        status=status,
        reason=reason,
        k_per_h=k,
        clean_hours=clean_hours,
        mean_delta_t=mean_dt,
        drop_c=total_drop,
        k_baseline=k_base,
        baseline_nights=len(ks),
        heating_hours=heating_hours,
        degree_hours=degree_hours,
        demand_index=demand,
        demand_baseline=demand_base,
        flags=flags,
        events=events,
    )


def suppress_house_wide(assessments: list[ThermalAssessment]) -> list[ThermalAssessment]:
    """Drop `cooling_faster` when enough rooms share it that the cause is the weather."""
    measured = [a for a in assessments if a.status == "ok"]
    flagged = [a for a in measured if "cooling_faster" in a.flags]
    if len(flagged) < HOUSE_WIDE_MIN_ROOMS or len(flagged) < HOUSE_WIDE_SHARE * len(measured):
        return assessments
    return [
        replace(a, flags=[f for f in a.flags if f != "cooling_faster"], house_wide=True)
        if a in flagged
        else a
        for a in assessments
    ]


_EVENT_TEXT = {
    "opening_while_heating": "opened while heating",
    "long_opening": "open a long time in the cold",
    "tado_window_open": "Tado detected an open window",
    "ac_heating_conflict": "A/C cooling while the radiators heated",
}


def describe(a: ThermalAssessment) -> str:
    parts: list[str] = []
    if a.status == "ok" and a.k_per_h is not None:
        s = f"overnight heat loss {a.k_per_h:.3f}/h"
        if a.tau_h is not None:
            s += f" (time constant {a.tau_h:.0f} h)"
        if a.k_baseline is not None:
            s += f", usual {a.k_baseline:.3f}/h"
        parts.append(s)
    else:
        parts.append(f"heat loss not measured ({a.reason})")
    if "cooling_faster" in a.flags:
        parts.append("losing heat faster than usual")
    if a.house_wide:
        parts.append("the whole flat cooled faster than usual (weather, not this room)")
    if "heating_demand_up" in a.flags and a.demand_index and a.demand_baseline:
        parts.append(f"heating working {a.demand_index / a.demand_baseline:.1f}× harder than usual")
    by_type: dict[str, list[dict]] = {}
    for e in a.events:
        by_type.setdefault(e["type"], []).append(e)
    for kind, evs in by_type.items():
        minutes = sum(e["minutes"] for e in evs)
        parts.append(f"{len(evs)}× {_EVENT_TEXT[kind]} ({minutes:.0f} min)")
    return f"{a.room_name}: " + "; ".join(parts)
