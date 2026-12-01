"""Learn an appliance's programs from its own cycle history.

Replaces the hand-typed program ranges (`_DEVICE_PROGRAM_BENCHMARKS` in train.py) as
the thing ml-analyst classifies against. Those ranges were measured once per program
and missed what the appliances actually run: 46% of washing-machine cycles matched no
range (docs/ml-classifier-investigation.md). Here the programs are *found*:

1. every closed cycle in the history → a feature vector (cycles.cycle_features);
2. k-means for k in 2..6 on standardised features; keep the k with the best
   silhouette whose every cluster holds at least MIN_CLUSTER_SIZE cycles and
   MIN_CLUSTER_SHARE of them (tiny clusters are split-cycle fragments, not programs);
3. each cluster is *named* after the benchmarks whose duration, heating and energy
   ranges contain its cycles (two names when the features cannot separate two
   programs — see _benchmark_names); a cluster no benchmark covers gets a
   descriptive "Unlisted program" name. To name one, measure it and add it to the
   benchmark table — the next retrain picks the name up.

Inference is nearest-centroid with a per-program radius (RADIUS_QUANTILE of member
distances × RADIUS_SLACK). A cycle outside every radius is reported as unrecognised
rather than forced onto the closest program.
"""
from __future__ import annotations

from typing import cast

import numpy as np
import pandas as pd
import structlog
from sklearn.cluster import KMeans
from sklearn.metrics import silhouette_score

from .cycles import Cycle, cycle_features, extract_cycles

logger = structlog.get_logger()

FEATURES = ["log_duration_min", "log_energy_kwh_x10", "heating_min", "mean_w"]
MIN_CYCLES = 20
K_RANGE = range(2, 7)
MIN_CLUSTER_SIZE = 5
MIN_CLUSTER_SHARE = 0.05
RADIUS_QUANTILE = 0.95
RADIUS_SLACK = 1.5
MIN_RADIUS = 0.75  # standardised units; keeps a very tight cluster from rejecting everything
NAME_MIN_SHARE = 0.25
NAME_MIN_SHARE_EACH = 0.10


def _in(value: float, bounds: tuple[float, float] | list[float]) -> bool:
    return bounds[0] <= value <= bounds[1]


def _matches(c: Cycle, b: dict) -> bool:
    return (
        _in(c.duration_min, b["duration_range"])
        and _in(c.heating_min, b["heating_range"])
        and _in(c.energy_kwh, b["energy_range"])
    )


def _benchmark_names(members: list[Cycle], benchmarks: list[dict] | None) -> list[dict]:
    """The benchmarks that name a cluster, most-matched first — or [] for "Unlisted".

    Judged on the cluster's cycles, not its median: programs these features cannot
    tell apart (the washing machine's two 40 °C programs) share one cluster whose
    median sits between both benchmarks and inside neither. Each benchmark counts if
    it covers NAME_MIN_SHARE_EACH of the cycles; the cluster is named when those
    benchmarks together cover NAME_MIN_SHARE. The shares are low because each
    benchmark's ranges come from a single measured run.
    """
    n = len(members)
    candidates = []
    for b in benchmarks or []:
        hits = {i for i, c in enumerate(members) if _matches(c, b)}
        if len(hits) >= NAME_MIN_SHARE_EACH * n:
            candidates.append((hits, b))
    candidates.sort(key=lambda x: -len(x[0]))
    covered: set[int] = set().union(*(h for h, _ in candidates)) if candidates else set()
    if len(covered) < NAME_MIN_SHARE * n:
        return []
    return [b for _, b in candidates]


def _choose_k(Z: np.ndarray) -> tuple[int, np.ndarray, float | None]:
    n = len(Z)
    min_size = max(MIN_CLUSTER_SIZE, int(np.ceil(MIN_CLUSTER_SHARE * n)))
    best: tuple[int, np.ndarray, float] | None = None
    for k in K_RANGE:
        if n < k * min_size:
            break
        # sklearn ships no py.typed; pyright reads n_init's "auto" default as `str`.
        km = KMeans(n_clusters=k, n_init=20, random_state=0).fit(Z)  # pyright: ignore[reportArgumentType]
        labels = np.asarray(km.labels_, dtype=int)
        if np.bincount(labels, minlength=k).min() < min_size:
            continue
        score = float(silhouette_score(Z, labels))
        if best is None or score > best[2]:
            best = (k, labels, score)
    if best is None:
        return 1, np.zeros(n, dtype=int), None
    return best


def fit_program_classifier(
    cycles: list[Cycle],
    benchmarks: list[dict] | None,
    version: str,
) -> dict | None:
    closed = [c for c in cycles if c.closed]
    if len(closed) < MIN_CYCLES:
        return None

    X = np.array([cycle_features(c) for c in closed], dtype=np.float64)
    mean = X.mean(axis=0)
    std = X.std(axis=0)
    std[std == 0] = 1.0
    Z = (X - mean) / std
    k, labels, silhouette = _choose_k(Z)

    programs: list[dict] = []
    used_names: dict[str, int] = {}
    for label in range(k):
        members = labels == label
        Zm = Z[members]
        centroid = Zm.mean(axis=0)
        dist = np.linalg.norm(Zm - centroid, axis=1)
        radius = max(float(np.quantile(dist, RADIUS_QUANTILE)) * RADIUS_SLACK, MIN_RADIUS)

        dur = float(np.median([c.duration_min for c, m in zip(closed, members) if m]))
        heat = float(np.median([c.heating_min for c, m in zip(closed, members) if m]))
        kwh_all = np.array([c.energy_kwh for c, m in zip(closed, members) if m])
        kwh = float(np.median(kwh_all))

        matched = _benchmark_names([c for c, m in zip(closed, members) if m], benchmarks)
        if matched:
            name = " / ".join(b["name"] for b in matched)
        else:
            kind = "unheated" if heat < 2 else f"{heat:.0f} min heating"
            name = f"Unlisted program (~{dur:.0f} min, {kind}, ~{kwh:.2f} kWh)"
        used_names[name] = used_names.get(name, 0) + 1
        if used_names[name] > 1:
            name = f"{name} #{used_names[name]}"

        programs.append(
            {
                "name": name,
                "centroid": centroid.tolist(),
                "radius": radius,
                "cycles": int(members.sum()),
                "share": float(members.mean()),
                "median_duration_min": dur,
                "median_heating_min": heat,
                "median_kwh": kwh,
                "p10_kwh": float(np.quantile(kwh_all, 0.1)),
                "p90_kwh": float(np.quantile(kwh_all, 0.9)),
                "benchmarks": [b["name"] for b in matched],
            }
        )

    programs.sort(key=lambda p: p["cycles"], reverse=True)
    return {
        "version": version,
        "features": FEATURES,
        "feature_mean": mean.tolist(),
        "feature_std": std.tolist(),
        "programs": programs,
        "cycles": len(closed),
        "silhouette": silhouette,
        "first_cycle": closed[0].start.isoformat(),
        "last_cycle": closed[-1].start.isoformat(),
    }


def merge_readings(archived: pd.DataFrame, live: pd.DataFrame) -> pd.DataFrame:
    """Archived raw readings before each plug's first live reading, live ones after.

    Per plug, so a plug whose live history starts later is not cut short by another's.
    """
    if archived.empty:
        return live
    if live.empty:
        return archived
    first_live: dict[int, pd.Timestamp] = {}
    for d, t in zip(live["device_id"], live["time"]):
        d = int(d)
        if d not in first_live or t < first_live[d]:
            first_live[d] = t
    keep = [d not in first_live or t < first_live[d] for d, t in zip(archived["device_id"], archived["time"])]
    merged = pd.concat([archived.loc[keep], live], ignore_index=True)
    return cast(pd.DataFrame, merged.sort_values("time")).reset_index(drop=True)


def fit_programs(
    readings: pd.DataFrame,
    benchmarks: dict[int, list[dict] | None],
    version: str,
) -> dict[int, dict]:
    """A program classifier per plug in `benchmarks` (keys = the cycle appliances)."""
    out: dict[int, dict] = {}
    for device_id, device_benchmarks in benchmarks.items():
        own = cast(pd.DataFrame, readings.loc[readings["device_id"] == device_id])
        cycles = extract_cycles(list(own["time"]), list(own["value_num"]))
        model = fit_program_classifier(cycles, device_benchmarks, version)
        if model is None:
            logger.warning("program_classifier_skipped", device_id=device_id, cycles=len(cycles), min_cycles=MIN_CYCLES)
            continue
        out[device_id] = model
        logger.info(
            "program_classifier_trained",
            device_id=device_id,
            cycles=model["cycles"],
            programs=len(model["programs"]),
            silhouette=model["silhouette"],
        )
        for p in model["programs"]:
            logger.info(
                "program_learned",
                device_id=device_id,
                name=p["name"],
                cycles=p["cycles"],
                median_duration_min=round(p["median_duration_min"], 1),
                median_heating_min=round(p["median_heating_min"], 1),
                median_kwh=round(p["median_kwh"], 3),
            )
    return out
