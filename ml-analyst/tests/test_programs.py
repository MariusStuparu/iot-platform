from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.cycles import Cycle, cycle_features, extract_cycles
from src.db import WashReading
from src.inference import _latest_completed_cycle
from src.programs import classify, describe

T0 = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)


def _cycle(duration: float, kwh: float, heating: float) -> Cycle:
    return Cycle(
        start=T0,
        end=T0 + timedelta(minutes=duration),
        duration_min=duration,
        energy_kwh=kwh,
        heating_min=heating,
        peak_w=2000.0,
        closed=True,
    )


def _classifier(*programs: tuple[str, Cycle, float]) -> dict:
    """Identity scaling, so centroids are raw feature vectors."""
    return {
        "feature_mean": [0.0, 0.0, 0.0, 0.0],
        "feature_std": [1.0, 1.0, 1.0, 1.0],
        "programs": [
            {
                "name": name,
                "centroid": cycle_features(c),
                "radius": radius,
                "median_kwh": c.energy_kwh,
                "p10_kwh": c.energy_kwh * 0.8,
                "p90_kwh": c.energy_kwh * 1.2,
            }
            for name, c, radius in programs
        ],
    }


HOT = _cycle(50, 0.34, 10)
COLD = _cycle(36, 0.07, 1)
ENTRY = {
    "device_name": "PLUG washing",
    "program_classifier": _classifier(("40 °C", HOT, 60.0), ("Unheated", COLD, 60.0)),
}


def test_learned_classifier_picks_the_nearest_program() -> None:
    match = classify(_cycle(48, 0.36, 11), ENTRY)
    assert match is not None
    assert match.recognised
    assert match.name == "40 °C"
    assert match.source == "learned"
    assert match.deviation(0.36) == pytest.approx(5.9)


def test_far_from_every_program_is_unrecognised() -> None:
    match = classify(_cycle(120, 1.1, 28), ENTRY)  # a 60 °C cotton wash it never learned
    assert match is not None
    assert not match.recognised
    text = describe("PLUG washing", _cycle(120, 1.1, 28), match)
    assert text.startswith("PLUG washing: unrecognised cycle — 120 min, 1.100 kWh, 28 min heating")


def test_benchmark_fallback_reports_nearest_as_unrecognised() -> None:
    entry = {
        "program_benchmarks": [
            {"name": "Auto", "heating_range": (17, 26), "duration_range": (60, 90), "energy_range": (0.6, 0.87), "energy_expected": 0.734},
        ]
    }
    inside = classify(_cycle(62, 0.7, 20), entry)
    outside = classify(_cycle(38, 0.98, 29), entry)
    assert inside is not None and inside.recognised and inside.source == "benchmarks"
    assert outside is not None and not outside.recognised


def test_description_uses_the_device_name() -> None:
    # The old path said "Washing machine:" for the dishwasher too.
    match = classify(HOT, ENTRY)
    assert match is not None
    assert describe("PLUG dishes", HOT, match).startswith("PLUG dishes: 40 °C — 50 min, 0.340 kWh (+0.0% vs typical")


def _readings(points: list[tuple[float, float]]) -> list[WashReading]:
    return [WashReading(time=T0 + timedelta(minutes=m), power_w=w) for m, w in points]


def test_latest_completed_cycle_waits_for_the_end() -> None:
    readings = _readings([(0, 500), (5, 2000), (10, 500), (15, 500), (20, 0)])
    assert _latest_completed_cycle(readings, None, now=T0 + timedelta(minutes=22)) is None
    cycle = _latest_completed_cycle(readings, None, now=T0 + timedelta(minutes=30))
    assert cycle is not None
    assert cycle.heating_min == pytest.approx(5.0)
    assert cycle.duration_min == pytest.approx(20.0)


def test_latest_completed_cycle_skips_one_already_written() -> None:
    readings = _readings([(0, 500), (5, 500), (10, 0)])
    written_at = T0 + timedelta(minutes=20)
    assert _latest_completed_cycle(readings, written_at, now=T0 + timedelta(minutes=40)) is None


def test_extract_cycles_matches_training_copy() -> None:
    # Same inputs as ml/tests/test_cycles.py::test_energy_is_carry_forward_not_capped_riemann.
    times = [T0 + timedelta(minutes=m) for m in (0, 4, 14, 24, 30)]
    (c,) = extract_cycles(times, [2000.0, 100.0, 100.0, 100.0, 0.0])
    assert c.energy_kwh == pytest.approx(2000 * 4 / 60 / 1000 + 100 * 26 / 60 / 1000)
