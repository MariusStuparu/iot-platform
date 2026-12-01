"""Appliance cycles (a wash, a dishwasher run) from raw plug power readings.

A cycle is a run of readings above ACTIVE_WATTS with no gap between them longer
than CYCLE_GAP_SECONDS, lasting at least MIN_CYCLE_SECONDS.

Energy and heating time are integrated CARRY-FORWARD: plug readings are change-only,
so each reading holds until the next one. The previous integrator (right Riemann sum
with every gap capped at 120 s, written for HC3's ~1-minute polling) under-counted
dishwasher cycles by ~45% once readings became sparse, and its "heating minutes"
counted readings above 1 kW rather than minutes. Each hold is capped at
MAX_HOLD_SECONDS so a reading followed by an outage cannot integrate for days (plug
189 once produced an 838 kWh "cycle" across the 24-day HC3 bridge outage).

ml-analyst/src/cycles.py duplicates this module for inference (no shared library, by
design) — the classifier's centroids are only meaningful if both measure the same
way. Change both or neither.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

ACTIVE_WATTS = 20.0
HEATING_WATTS = 1000.0
CYCLE_GAP_SECONDS = 600.0
MIN_CYCLE_SECONDS = 180.0
MAX_HOLD_SECONDS = 900.0


@dataclass(frozen=True, slots=True)
class Cycle:
    start: datetime
    end: datetime  # when the last active reading stopped holding
    duration_min: float
    energy_kwh: float
    heating_min: float
    peak_w: float
    closed: bool  # a reading after the cycle (the drop to idle) has been seen

    @property
    def mean_w(self) -> float:
        return self.energy_kwh * 60_000.0 / self.duration_min if self.duration_min else 0.0


def extract_cycles(times: list[datetime], watts: list[float], now: datetime | None = None) -> list[Cycle]:
    """Every cycle in time-ordered readings.

    The last active reading of a cycle holds until the next reading (the drop to
    idle). When there is none yet, it holds until `now` (capped) and the cycle is
    reported with `closed=False`; without `now` it holds for zero seconds.
    """
    n = len(times)
    if n == 0:
        return []
    w = np.asarray(watts, dtype=np.float64)
    active = np.flatnonzero(w > ACTIVE_WATTS)
    if len(active) == 0:
        return []

    segments: list[tuple[int, int]] = []
    seg_start = prev = int(active[0])
    for i in active[1:]:
        i = int(i)
        if (times[i] - times[prev]).total_seconds() > CYCLE_GAP_SECONDS:
            segments.append((seg_start, prev))
            seg_start = i
        prev = i
    segments.append((seg_start, prev))

    cycles: list[Cycle] = []
    for s, e in segments:
        holds: list[float] = []
        for i in range(s, e + 1):
            if i + 1 < n:
                hold = (times[i + 1] - times[i]).total_seconds()
            elif now is not None:
                hold = (now - times[i]).total_seconds()
            else:
                hold = 0.0
            holds.append(min(max(hold, 0.0), MAX_HOLD_SECONDS))
        h = np.asarray(holds)
        seg_w = w[s : e + 1]
        end = times[e] + timedelta(seconds=float(h[-1]))
        duration = (end - times[s]).total_seconds()
        if duration < MIN_CYCLE_SECONDS:
            continue
        cycles.append(
            Cycle(
                start=times[s],
                end=end,
                duration_min=duration / 60.0,
                energy_kwh=float((seg_w * h).sum()) / 3_600_000.0,
                heating_min=float(h[seg_w > HEATING_WATTS].sum()) / 60.0,
                peak_w=float(seg_w.max()),
                closed=e + 1 < n,
            )
        )
    return cycles


def cycle_features(c: Cycle) -> list[float]:
    """The classifier's feature vector. Logs tame the long tail of durations/energies."""
    return [
        float(np.log1p(c.duration_min)),
        float(np.log1p(c.energy_kwh * 10.0)),
        c.heating_min,
        c.mean_w,
    ]
