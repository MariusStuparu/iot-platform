# ml — Model Training Toolchain

Mac-side training pipeline for the IoT sensor platform's ML models. It runs on the developer's machine (MacBook Pro), reaches the cluster through `kubectl port-forward`, trains every model
in one pass and uploads a single serialised bundle to Garage.

The bundle is consumed by the `ml-analyst` pod, which loads it at startup, scores new data every 30 minutes and writes facts (`ml_anomaly_*`, `wash_cycle_summary`, `ml_forecast_energy`).

**This is not a Kubernetes service.** There is no Dockerfile. Training runs infrequently (monthly, or after sensor topology changes).

---

## Quick start

```bash
# 1. Credentials
cd ml
cp .env.example .env
# Edit .env — fill in POSTGRES_PASSWORD, STORAGE_ACCESS_KEY, STORAGE_SECRET_KEY

# 2. Port-forwards (TimescaleDB on the Pi cluster, Garage on the NAS cluster)
just port-forward

# 3. Train — dry run first, then for real
just train --no-upload   # train + log, write nothing
just train               # train + upload the bundle
```

> **Tip — training hangs on connect?** Two causes seen in practice:
>
> - **Stale port-forward.** The `kubectl port-forward` process stays alive and holds the port, but no data flows. Kill it and restart: `just port-forward`.
> - **`.env` points at the LAN, and the Mac's Python cannot reach it.** macOS *Local Network* privacy can block the uv-managed Python from `192.168.0.x` while `curl` works fine — the symptom is a
>   connect timeout to `192.168.0.150:61900` or `:30801`. Point both endpoints at the port-forwards instead; environment variables override `.env`:
>   `POSTGRES_HOST=localhost POSTGRES_PORT=5432 STORAGE_ENDPOINT=localhost:9000 uv run python -m ml.run_training`.

---

## What gets trained

| `sensor_type` | Source | Model | Features | Scored by ml-analyst as |
|---|---|---|---|---|
| `interior` | `temp_hour_avg` (+ `exterior_sensors`) | IsolationForest per device | avg, min, max, hour, weekday (+ exterior temp) | `ml_anomaly_temp` |
| `exterior` | `exterior_sensors` | IsolationForest per device | value, hour, weekday | `ml_anomaly_temp` |
| `energy` | gap-filled plug watts (below) | IsolationForest per plug — *continuous loads only* | watts, hour, weekday | `ml_anomaly_energy` |
| `current` | `plug_current_hourly` | IsolationForest per AMP meter | amps, hour, weekday | `ml_anomaly_current` |
| `voltage` | `plug_voltage_hourly` | IsolationForest per VOLT meter | volts, hour, weekday | `ml_anomaly_voltage` |
| `energy_forecast` | gap-filled plug watts → daily kWh | per-plug forecaster *selection* (below) | — | `ml_forecast_energy` |
| `program_classifier` | raw plug readings → appliance cycles | k-means programs per cycle appliance (below) | log duration, log kWh, heating min, mean W | `wash_cycle_summary` |

Batteries are not trained here. They were an IsolationForest over `batteries_drain.daily_drain` until 2026-10-04, but
that column is a within-day range over a once-a-day poll — 0 or one coarse step — so the model flagged flat batteries
as anomalous every hour. ml-analyst now fits each battery's level series directly at inference time
(`ml-analyst/src/battery.py`, `ml_forecast_battery`); old bundles' `"battery"` entries are ignored.

Every IsolationForest uses `contamination=0.05`, `n_estimators=100`, `random_state=42`. A device with fewer than `MIN_ROWS_PER_DEVICE` rows in the window is skipped.

### Plug energy: why a gap-filled series

Plug readings are ingested **on change only** (see `CLAUDE.md` § Z2M plug readings). An hour with no row means "power unchanged since the last reading" — not zero, and not missing. Training on
`plug_power_hourly` therefore saw almost none of a plug's normal idle hours: the washing machine had ~100 rows in 90 days, all of them during washes.

`ml/energy.py` rebuilds the series the mailer bills from (`plug_energy_hourly` + `last_power`):

- an hour with readings → their average;
- an empty hour → the last reported wattage, carried forward;
- carry stops after **24 h** of silence (the plug is presumed offline; the hour is unknown and skipped) — **unless** the last reading was idle (≤ 5 W), which carries indefinitely. The washing
  machine sits at 0 W for days and the dishwasher's FGWP102 at ~1.3 W standby; without this rule their idle days read as "offline". The worst case for a plug that really went offline while idle
  is 5 W ≈ 0.12 kWh/day.

`ml-analyst/src/energy.py` duplicates these functions for inference (no shared library, by design). **Change both or neither** — a model trained on one series definition and scored on another
silently mis-scores.

### Plug energy: history from cold storage

`plug_energy_hourly` could only be backfilled from raw readings, which TimescaleDB keeps for 30 days, so it starts at 2026-08-23. Training extends it backwards to `ENERGY_HISTORY_DAYS` (180) by
reading the archiver's daily Parquet files (`sensor_readings/YYYY/MM/DD/data.parquet`) and recomputing the aggregate's `AVG` / `LAST` per UTC hour (`ml/archive.py`). On the 1,183 hours where both
exist, the two agree to float precision. Plug power history in the archive begins 2026-04-23.

Mind the discontinuities in that history: the plugs moved from HC3 to Zigbee2MQTT in August 2026, device 193 is a *different physical plug* since 2026-09-09 (same ids), and the June–July HC3 bridge
outage left multi-day gaps (those days are unknown, not zero).

### Plug energy: hourly anomalies only for continuous loads

On the gap-filled series, a plug that is idle most of the time — the washing machine (active 6% of hours), the dishwasher (3%) — teaches the forest that "idle" is normal and every wash is an
outlier: measured over 30 days, the new model would have flagged 20 of 64 active washing-machine hours. A plug active in less than **10%** of its hours therefore gets `"model": None` (the entry is kept
— it carries the program classifier and `program_benchmarks`). Its unit of anomaly is the cycle, not the hour.

### Plug energy: forecasting

`ml/forecast.py` builds the daily kWh table (local days in `ENERGY_TZ`; a day with more than 2 unknown hours is excluded) and runs a **rolling-origin backtest** over the last
`FORECAST_BACKTEST_DAYS` (35) origins × 1–7 day horizons. Candidates:

| Method | Forecast for a day |
|---|---|
| `mean7` | mean of the last 7 complete days |
| `median14` | median of the last 14 |
| `mean28` | mean of the last 28 |
| `dow4` | mean of the same weekday over the last 4 weeks |

Each plug keeps the method with the lowest backtest MAE, plus the 10th/90th percentiles of its backtest errors (daily and 7-day sum) as the published 80% range. The whole-metered-house total is the
**sum** of the plug forecasts, so the two can never disagree; its range comes from backtesting that sum. A plug with fewer than 14 complete days is not forecast.

**Why no learned regressor:** on 2026-09-30 a `HistGradientBoostingRegressor` on the same daily features (weekday, horizon, 7/28-day means, 14-day median, same-weekday mean, last value) was
backtested alongside these and did not win on any plug:

| MAE kWh/day | dishes | fridge | computers | dryer+ac | washing | midea | dell |
|---|---|---|---|---|---|---|---|
| best baseline | **0.43** | **0.19** | **0.64** | **1.01** | **0.44** | **0.85** | **0.16** |
| gradient boosting | 0.53 | 0.25 | 0.74 | 1.19 | 0.46 | — | — |

Plug consumption here follows occupancy and appliance use, which daily history cannot see. Re-test before adding a learned model — the obvious missing input is exterior temperature for the two A/C
plugs.

Typical accuracy (2026-09-30 selection): fridge ±0.2 kWh/day on ~2.2; computers ±0.6 on ~2.1; the metered total ±2.1 kWh/day on ~7, 80% weekly range roughly −12 / +6 kWh. The event-driven plugs
(washing, dishes, dryer+ac, midea) are as good as their owner's schedule is regular — which is to say, loosely.

### Appliance programs: cycles and the learned classifier

For each cycle appliance (the plugs with hourly scoring off — dishwasher 61, washing machine 193), training rebuilds every cycle in the history from raw readings (archive + live) and learns the
programs it actually runs. The background is in [`docs/ml-classifier-investigation.md`](../docs/ml-classifier-investigation.md).

**Cycles** (`ml/cycles.py`): readings above 20 W with no gap between them over 10 minutes, lasting at least 3 minutes. Energy and heating time are integrated **carry-forward** — each reading holds
until the next — with each hold capped at 15 minutes so an outage cannot integrate for days. Heating time is minutes above 1 kW. (The previous integrator capped every gap at 120 s and counted
readings above 1 kW as "minutes"; on change-only data it under-reported every cycle by 27–43%.) Real within-cycle holds: p99 363 s on the dishwasher, 150 s on the washing machine.
`ml-analyst/src/cycles.py` is an identical copy — **change both or neither**.

**Programs** (`ml/programs.py`): k-means on standardised features for k = 2..6, keeping the best silhouette among the k whose every cluster holds ≥ 5 cycles and ≥ 5% of them (smaller clusters are
split-cycle fragments). A plug with fewer than 20 closed cycles keeps only the benchmark ranges. Each program gets a radius (95th percentile of its members' distance × 1.5); ml-analyst reports a cycle
outside every radius as *unrecognised* instead of forcing it onto the nearest program.

**Names** come from `_DEVICE_PROGRAM_BENCHMARKS` in `train.py`: a cluster takes the name of every benchmark that covers ≥ 10% of its cycles, provided together they cover ≥ 25% — two names when the
features cannot tell two programs apart. Anything else is named after its shape, e.g. `Unlisted program (~36 min, unheated, ~0.07 kWh)`. **To name an unlisted program, measure it once and add it to
the benchmark table**; the next `just train` picks it up. Learned on 2026-09-30:

| Plug | Program | Cycles | Median |
|---|---|---|---|
| 61 dishwasher | Auto 45-65°C | 32 | 62 min, 20 min heating, 0.70 kWh |
| 61 dishwasher | *Unlisted* | 19 | 80 min, 28 min heating, 0.98 kWh |
| 61 dishwasher | Quick 1 hour | 16 | 39 min, 29 min heating, 0.98 kWh |
| 193 washing | Mixed colors 40°C / Quick wash 40°C | 80 | 50 min, 10 min heating, 0.34 kWh |
| 193 washing | *Unlisted* (unheated) | 75 | 36 min, 1 min heating, 0.07 kWh |

Replaying the history through the classifier: dishwasher 65/67 recognised with energy deviation p10 −12% / p50 0% / p90 +10%; washing machine 150/155 recognised. A wash interrupted by a pause over
10 minutes splits into two cycles, and the fragment usually comes back unrecognised — correct, but worth knowing when reading those facts.

A supervised classifier is not possible yet — there are no labels. See the investigation for what would change that (Midea sessions; dryer vs A/C on plug 189).

---

## Model bundle format

One `joblib`-serialised dict. Integer keys are devices; the two string keys are metadata. **Count devices with `isinstance(k, int)`, not `k != "version"`.**

```python
{
    "version": "YYYY-MM-DD",
    <device_id: int>: {
        "model": IsolationForest | None,    # None: energy plug with hourly scoring off
        "sensor_type": "interior" | "exterior" | "energy" | "current" | "voltage",
        "device_name": str,
        "room_name": str,
        "feature_count": int,
        "training_rows": int,
        # interior: "exterior_temp_mean"
        # energy:   "feature_source": "gapfilled_watts", "active_share", "reported_rows",
        #           "program_benchmarks": list[dict] | None,
        #           "program_classifier": {            # cycle appliances with ≥ 20 cycles
        #               "features": [...], "feature_mean": [...], "feature_std": [...],
        #               "programs": [{"name", "centroid", "radius", "cycles", "share",
        #                             "median_duration_min", "median_heating_min", "median_kwh",
        #                             "p10_kwh", "p90_kwh", "benchmarks": [str]}],
        #               "cycles": int, "silhouette": float | None, "first_cycle", "last_cycle",
        #           }
    },
    "energy_forecast": {
        "version": str, "tz": "Europe/Bucharest", "horizon_days": 7, "backtest_days": 35,
        "devices": {
            <device_id: int>: {
                "method": "mean7" | "median14" | "mean28" | "dow4",
                "backtest_mae": float, "method_mae": {method: float},
                "resid_q_day": [p10, p90], "resid_q_week": [p10, p90] | None,
                "complete_days": int, "mean_kwh_day": float, "backtest_points": int,
            },
        },
        "total": {"devices": [int], "backtest_mae": float, "resid_q_day": [...], "resid_q_week": [...]},
    },
}
```

### Garage layout

```
iot-cold-storage/
└── ml-models/
    └── anomaly/
        ├── YYYY-MM-DD/model.joblib   ← versioned archive (kept indefinitely)
        └── latest/model.joblib       ← overwritten on each run (pod reads this)
```

**Deploy order when the bundle shape changes:** deploy `ml-analyst` *first*, then upload. An older ml-analyst scoring a bundle with `"model": None` energy entries raises inside its energy block,
which also skips the current/voltage/wash-cycle passes for that cycle (it recovers once updated). The new ml-analyst handles old bundles: no `energy_forecast` key means no forecasts.

---

## Configuration

All settings are read from `.env` (pydantic-settings); environment variables override it.

| Variable | Default | Description |
|---|---|---|
| `POSTGRES_HOST` | `localhost` | Port-forward target |
| `POSTGRES_PORT` | `5432` | |
| `POSTGRES_USER` | `iot_admin` | |
| `POSTGRES_PASSWORD` | *(required)* | |
| `POSTGRES_DB` | `iot_sensors` | |
| `STORAGE_ENDPOINT` | `192.168.0.150:61900` | Garage S3 API; `localhost:9000` through `just port-forward` |
| `STORAGE_ACCESS_KEY` | *(required)* | Same key as in `iot-secrets` |
| `STORAGE_SECRET_KEY` | *(required)* | |
| `STORAGE_BUCKET` | `iot-cold-storage` | |
| `STORAGE_SECURE` | `false` | TLS — keep false for port-forward |
| `STORAGE_REGION` | `garage` | SigV4 region; must match Garage's `s3_region` |
| `TRAINING_DAYS` | `90` | History window for the IsolationForest models |
| `MIN_ROWS_PER_DEVICE` | `24` | Minimum rows to train a device model |
| `ENERGY_HISTORY_DAYS` | `180` | Plug history (live aggregate + Parquet archive) for forecaster selection |
| `ENERGY_TZ` | `Europe/Bucharest` | Local days/months for plug energy — same as the mailer's `MAIL_TZ` |
| `FORECAST_BACKTEST_DAYS` | `35` | Rolling-origin backtest length |

---

## Dependencies

Managed by uv as a member of the root workspace (`uv sync` at the repo root). `ml` and `ml-analyst` share one `uv.lock`, so they get the same scikit-learn — a pickled model only loads reliably on
the version that pickled it.

Key dependencies: `scikit-learn`, `joblib`, `asyncpg`, `minio` (generic S3 client, talks to Garage), `pyarrow` (archive Parquet), `pandas`, `numpy`, `pydantic-settings`, `structlog`.

Tests: `uv run pytest ml/tests`.

---

## Re-training schedule

Re-train when:

- a sensor or plug is added, moved, or replaced;
- a plug changes use (device 210 went from TV to Dell charger) — its forecaster and anomaly baseline are stale;
- the season turns — the A/C plugs' consumption is seasonal and the forecasters only see the last few weeks;
- the bundle is more than ~1 month old.

There is no automated schedule. Run `just train` manually.

---

## Verifying the upload

```bash
kubectl --context default -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage
rclone ls garage:iot-cold-storage/ml-models/anomaly/
```
