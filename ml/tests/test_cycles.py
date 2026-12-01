from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

from ml.cycles import MAX_HOLD_SECONDS, extract_cycles
from ml.programs import fit_program_classifier

T0 = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)


def _at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def _run(start_min: float, profile: list[tuple[float, float]]) -> tuple[list[datetime], list[float]]:
    """(minutes after start, watts) steps; each value holds until the next step.

    Steps longer than 5 minutes are re-reported every 5 minutes, as real plugs do
    (within-cycle holds: p99 363 s on the dishwasher, 150 s on the washing machine).
    """
    times: list[datetime] = []
    watts: list[float] = []
    for (m, w), nxt in zip(profile, [p[0] for p in profile[1:]] + [None]):
        t = m
        while True:
            times.append(_at(start_min + t))
            watts.append(w)
            t += 5
            if nxt is None or t >= nxt or w <= 20:
                break
    return times, watts


def test_energy_is_carry_forward_not_capped_riemann() -> None:
    # Heater at 2000 W reported once, holding 4 minutes (the old 120 s cap kept 2 of them).
    times, watts = [_at(0), _at(4), _at(14), _at(24), _at(30)], [2000.0, 100.0, 100.0, 100.0, 0.0]
    (c,) = extract_cycles(times, watts)
    assert c.energy_kwh == pytest.approx(2000 * 4 / 60 / 1000 + 100 * 26 / 60 / 1000)
    assert c.heating_min == pytest.approx(4.0)  # minutes above 1 kW, not a reading count
    assert c.duration_min == pytest.approx(30.0)
    assert c.closed


def test_a_hold_across_an_outage_is_capped() -> None:
    # The drop-to-idle reading arrives three days later (bridge outage).
    times, watts = [_at(0), _at(5), _at(3 * 24 * 60)], [450.0, 460.0, 0.0]
    (c,) = extract_cycles(times, watts)
    assert c.duration_min == pytest.approx(5 + MAX_HOLD_SECONDS / 60)
    assert c.energy_kwh < 0.2


def test_cycles_split_on_a_long_active_gap() -> None:
    a_t, a_w = [_at(0), _at(5), _at(10)], [500.0, 500.0, 0.0]
    b_t, b_w = [_at(60), _at(65), _at(70)], [500.0, 500.0, 0.0]
    assert len(extract_cycles(a_t + b_t, a_w + b_w)) == 2


def test_an_unclosed_cycle_holds_until_now() -> None:
    times, watts = [_at(0), _at(5)], [300.0, 310.0]
    (c,) = extract_cycles(times, watts, now=_at(9))
    assert not c.closed
    assert c.duration_min == pytest.approx(9.0)


def test_short_blips_are_not_cycles() -> None:
    times, watts = [_at(0), _at(1)], [800.0, 0.0]
    assert extract_cycles(times, watts) == []


def _synthetic_cycles() -> list:
    """40 hot ~50-min cycles (~0.4 kWh) and 40 cold ~35-min cycles (~0.07 kWh), jittered."""
    rng = random.Random(0)
    times: list[datetime] = []
    watts: list[float] = []
    for i in range(40):
        heat_end = 15 + rng.uniform(-1.0, 1.0)
        end = 50 + rng.uniform(-2.0, 2.0)
        t, w = _run(i * 24 * 60, [(0, 150.0), (5, 2000.0 + rng.uniform(-50, 50)), (heat_end, 150.0), (end, 0.0)])
        times += t
        watts += w
        t, w = _run(i * 24 * 60 + 600, [(0, 110.0 + rng.uniform(-10, 10)), (35 + rng.uniform(-2, 2), 0.0)])
        times += t
        watts += w
    order = sorted(range(len(times)), key=times.__getitem__)
    return extract_cycles([times[i] for i in order], [watts[i] for i in order])


BENCH = [
    {"name": "Hot 40", "duration_range": (45, 55), "heating_range": (9, 13), "energy_range": (0.3, 0.5), "energy_expected": 0.4},
]


def test_classifier_finds_both_programs_and_names_the_benchmarked_one() -> None:
    model = fit_program_classifier(_synthetic_cycles(), BENCH, "t")
    assert model is not None
    names = sorted(p["name"] for p in model["programs"])
    assert len(names) == 2
    assert "Hot 40" in names
    assert any(n.startswith("Unlisted program (~35 min, unheated") for n in names)
    assert sum(p["cycles"] for p in model["programs"]) == 80


def test_classifier_needs_enough_cycles() -> None:
    assert fit_program_classifier(_synthetic_cycles()[:10], BENCH, "t") is None
