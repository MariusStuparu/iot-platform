# Can a learned classifier earn insights from the plugs?

*Investigation, 2026-09-30. Data: every `power` reading from the seven PLUG devices, 2026-04-23 → 2026-09-30 —
the Garage Parquet archive (2026-02-27 → 2026-09-04) joined to live `sensor_readings`.*

> **Status — implemented 2026-09-30.** Bugs 1–4 below are fixed (`cycles.py`, one copy in `ml/ml/` and one in
> `ml-analyst/src/`), and recommendation 2 is live: `ml/ml/programs.py` learns each cycle appliance's programs and
> ml-analyst classifies by nearest centroid (`ml-analyst/src/programs.py`). Replaying the history through it:
> dishwasher 65/67 cycles recognised, deviation p10 −12% / p50 0% / p90 +10% (was −41% on every fact); washing
> machine 150/155 recognised. `wash_cycle_summary` facts written before that date carry the under-count.

## Short answer

**Not a supervised classifier — there are no labels to learn from.** The only ground truth for any plug is the
hand-measured program table in `ml/ml/train.py` (`_DEVICE_PROGRAM_BENCHMARKS`, 4 programs × 2 appliances, measured
once each), and the Midea A/C's own session facts. What *does* earn insight is **unsupervised cycle clustering**
on the two cycle appliances, and it turned up three things worth acting on before any model is built:

1. The live wash-cycle analysis under-reports energy by **27–43% on every cycle** — a measurement bug, not an
   efficiency finding.
2. The dishwasher's cycles are labelled "Washing machine" and all 33 land on one program.
3. The washing machine runs a program that is **missing from the benchmark table** — 46% of its cycles.

## Method

A *cycle* is the same thing `ml-analyst`'s `_detect_completed_cycle` looks for: a run of readings above 20 W with no
gap longer than 10 minutes, lasting at least 3 minutes. For each cycle: duration, energy, minutes above 1 kW
("heating"), peak and mean watts. Energy is integrated **carry-forward** (each reading holds until the next one),
which is what a change-only series means.

Clusters: k-means on standardised `log(duration)`, `log(kWh)`, heating minutes and mean watts, k chosen by
silhouette (GMM BIC agrees on the direction but keeps rising, as it does on small samples).

## Findings per appliance

| Plug | Cycles | Structure | Classifier value |
|---|---|---|---|
| 193 washing | 155 | 3 clusters (silhouette 0.55) | **High** — finds a program the table lacks |
| 61 dishwasher | 67 | 3 clusters (silhouette 0.58), match the table | Medium — the table is right; the measurement is wrong |
| 189 dryer+ac | 289 | no clean split (silhouette 0.94 at k=2 is one outlier) | Low without labels |
| 206 midea | 93 | 6 small clusters, season-driven | Low as a classifier; see "Midea" below |
| 185 computers | 33 | not cycle-shaped (continuous load) | None — forecasting and hourly anomaly fit it |

### Washing machine (193)

| Cluster | n | Duration | kWh | Heating | Reading |
|---|---|---|---|---|---|
| 1 | 78 | 49 min | 0.34 | 10 min | 40 °C programs ("Mixed colors" / "Quick wash") |
| 2 | 72 | 35 min | **0.07** | 1 min | **no benchmark matches** — an unheated program (cold / rinse+spin / 20 °C) |
| 0 | 5 | 10 min | 0.17 | 5 min | fragments (a cycle split by a >10 min pause) |

Against the benchmark energy ranges, only 65 of 155 cycles match any program. Cluster 2 is split roughly evenly
between the HC3 era (52) and the Zigbee2MQTT era (20), so it is behaviour, not an instrument artefact. Today every
one of those cycles is forced onto the nearest program by heating time — "Dark colors, 30 °C" — and reported as
using ~65% less than expected.

### Dishwasher (61)

| Cluster | n | Duration | kWh | Heating |
|---|---|---|---|---|
| 2 | 32 | 60 min | 0.69 | 20 min |
| 0 | 19 | 79 min | 0.98 | 28 min |
| 1 | 16 | 38 min | 0.98 | 29 min |

The 38-minute cluster is plausibly "Quick 1 hour" and the 60-minute one "Auto"; the 79-minute cluster sits between
the table's durations and would need a person to name it. On energy alone, measured with carry-forward, **61 of 67
cycles** fall inside some benchmark range. Yet all 33 live `wash_cycle_summary` facts say
"Auto 45-65°C" at −41% on average. The table is fine; the numbers fed into it are not (next section).

### Dryer + A/C (189)

Two appliances on one plug. The mean-watt histogram is continuous from 50 to 600 W with no gap to cut at, so
separating "dryer" from "A/C" would be guesswork. It needs labels (even a week of noting which one ran) or a
second plug.

### Midea A/C (206)

The one appliance *with* ground truth: midea-bridge writes `ac_started` / `ac_stopped` / `ac_settings_changed`
facts carrying mode and setpoint. That supports a **regression** rather than a classifier — kWh per session from
setpoint, mode, duration and outdoor temperature — which would answer "what does 22 °C cost against 24 °C?". It
needs a summer's worth of sessions; there are 93 cycles so far, all since the plug was added on 2026-08-11.

## Bugs found in the live cycle analysis (`ml-analyst/src/inference.py`)

Confirmed on live data: every `wash_cycle_summary` fact to date reports −27% to −43% "vs expected".

| Program matched | Facts | Avg deviation |
|---|---|---|
| Dishwasher → "Auto 45-65°C" | 33 | −41.1% |
| Washing → "Dark colors, 30 °C" | 54 | −26.6% |
| Washing → "Mixed colors, 40 °C" | 7 | −31.7% |
| Washing → "Cotton, 60 °C" | 2 | −42.6% |

1. **Energy integration caps each reading gap at 120 s.** Written for HC3's ~1-minute polling; under change-only
   ingestion a steady heater phase reports rarely (median largest gap 363 s on the dishwasher), so the cap throws
   energy away. Median dishwasher cycle: **0.49 kWh capped vs 0.88 kWh carry-forward**.
2. **"Heating minutes" counts readings above 1 kW, not minutes.** It only equalled minutes under 1-minute polling;
   now it depends on how chatty the plug is, and it is the fallback's discriminating feature.
3. **The description is hardcoded "Washing machine:"** for every device with benchmarks, including the
   dishwasher.
4. Carry-forward needs its own cap: the one 838 kWh "cycle" in the data is plug 189 integrated across the
   24-day HC3 bridge outage from 2026-06-27. The hourly series already caps carry at 24 h (`ml/ml/energy.py`);
   a cycle integrator should cap a single gap well below that.

## Recommendation

1. **Fix the cycle measurement first** (bugs 1–4). Every cycle insight is downstream of it; a classifier trained
   on today's numbers would learn the bug.
2. **Replace hand-typed ranges with learned centroids**: cluster each appliance's cycles at training time, have a
   person name each cluster once (and add the washing machine's missing unheated program), ship the named
   centroids in the bundle, and classify by nearest centroid with a distance cut-off for "unknown program". That
   is the "classifier learning" worth having — it re-fits itself as programs change, and it reports new behaviour
   instead of forcing it onto the nearest known program.
3. **Defer supervised models** until labels exist: Midea sessions (have them) for a cost-per-setpoint regression;
   the dryer/A/C split only with labels.

Nothing here ships to production yet; the analysis ran in a scratch session against the live data and the
archive.
