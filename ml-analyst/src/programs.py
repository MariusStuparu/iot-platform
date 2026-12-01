"""Classify an appliance cycle into a program.

Two sources, in order of preference, both carried in the plug's bundle entry:

- `program_classifier` — programs learned from the plug's own cycle history in
  ml/ml/programs.py. Nearest centroid in standardised feature space; a cycle outside
  every program's radius is *unrecognised* rather than forced onto the closest one.
  The expected energy is the program's own median, so the deviation reads as "this
  run versus how this program usually runs here".
- `program_benchmarks` — the hand-measured ranges (fallback for bundles trained
  before the classifier existed, or plugs with too few cycles to learn from).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .cycles import Cycle, cycle_features


@dataclass(frozen=True, slots=True)
class ProgramMatch:
    name: str  # the program — or, when not recognised, the nearest one
    recognised: bool
    expected_kwh: float
    typical_kwh: tuple[float, float] | None  # p10–p90 of the program's history
    source: str  # "learned" | "benchmarks"
    distance: float | None = None
    radius: float | None = None

    def deviation(self, energy_kwh: float) -> float:
        if not self.expected_kwh:
            return 0.0
        return round((energy_kwh - self.expected_kwh) / self.expected_kwh * 100.0, 1)


def classify_learned(cycle: Cycle, classifier: dict) -> ProgramMatch:
    x = np.asarray(cycle_features(cycle), dtype=np.float64)
    z = (x - np.asarray(classifier["feature_mean"])) / np.asarray(classifier["feature_std"])
    best: tuple[float, dict] | None = None
    for program in classifier["programs"]:
        d = float(np.linalg.norm(z - np.asarray(program["centroid"])))
        if best is None or d < best[0]:
            best = (d, program)
    assert best is not None, "a classifier always has at least one program"
    distance, program = best
    return ProgramMatch(
        name=program["name"],
        recognised=distance <= program["radius"],
        expected_kwh=program["median_kwh"],
        typical_kwh=(program["p10_kwh"], program["p90_kwh"]),
        source="learned",
        distance=round(distance, 3),
        radius=round(program["radius"], 3),
    )


def classify_benchmarks(cycle: Cycle, programs: list[dict]) -> ProgramMatch:
    for prog in programs:
        if (
            prog["heating_range"][0] <= cycle.heating_min <= prog["heating_range"][1]
            and prog["duration_range"][0] <= cycle.duration_min <= prog["duration_range"][1]
            and prog["energy_range"][0] <= cycle.energy_kwh <= prog["energy_range"][1]
        ):
            return ProgramMatch(prog["name"], True, prog["energy_expected"], None, "benchmarks")
    # Heating time separates cold from hot cycles best; report it as the nearest,
    # not as a match.
    nearest = min(programs, key=lambda p: abs(cycle.heating_min - sum(p["heating_range"]) / 2))
    return ProgramMatch(nearest["name"], False, nearest["energy_expected"], None, "benchmarks")


def classify(cycle: Cycle, entry: dict) -> ProgramMatch | None:
    if entry.get("program_classifier"):
        return classify_learned(cycle, entry["program_classifier"])
    if entry.get("program_benchmarks"):
        return classify_benchmarks(cycle, entry["program_benchmarks"])
    return None


def describe(device_name: str, cycle: Cycle, match: ProgramMatch) -> str:
    """One sentence for `facts.description` — the mailer and LLM read it verbatim."""
    run = f"{cycle.duration_min:.0f} min, {cycle.energy_kwh:.3f} kWh"
    if not match.recognised:
        return (
            f"{device_name}: unrecognised cycle — {run}, {cycle.heating_min:.0f} min heating "
            f"(nearest program: {match.name})"
        )
    dev = match.deviation(cycle.energy_kwh)
    sign = "+" if dev >= 0 else ""
    basis = "typical" if match.source == "learned" else "expected"
    return f"{device_name}: {match.name} — {run} ({sign}{dev:.1f}% vs {basis} {match.expected_kwh:.3f} kWh)"
