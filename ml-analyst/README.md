# ml-analyst

Long-running Kubernetes service that performs ML-powered anomaly detection and energy forecasting on IoT sensor data. It loads a pre-trained model bundle from Garage, then periodically scores recent
data against it and writes facts to TimescaleDB.

## Role in the System

`ml-analyst` is the **inference side** of the ML pipeline. It does not train anything — training is a separate offline job in `ml/`. The split keeps the pod lightweight (no scikit-learn fit calls at runtime) and makes the training cadence independent of the deployment lifecycle.

```
TimescaleDB ──▶ ml-analyst ──▶ facts (ml_anomaly_*, wash_cycle_summary, ml_forecast_energy)
                    ▲
Garage (model.joblib)
```

## What It Does

Every 30 minutes (configurable):

1. **Loads models** from Garage at `ml-models/anomaly/latest/model.joblib` on startup; refreshes the in-memory cache every 6 hours (every 12 cycles).
2. **Scores the latest hour per sensor** against its per-device Isolation Forest and writes a fact when `predict() == -1` and `decision_function() < -ANOMALY_THRESHOLD`:

   | Sensor type | Source | Features | Fact |
   |---|---|---|---|
   | interior | `temp_hour_avg` | avg, min, max, hour, weekday (+ exterior mean) | `ml_anomaly_temp` |
   | exterior | `exterior_sensors` | value, hour, weekday | `ml_anomaly_temp` |
   | energy | `plug_energy_hourly`, gap-filled | watts, hour, weekday | `ml_anomaly_energy` |
   | current / voltage | `plug_current_hourly` / `plug_voltage_hourly` | value, hour, weekday | `ml_anomaly_current` / `_voltage` |

3. **Energy anomalies score the last *complete* hour** of the gap-filled watts series (`src/energy.py`) — the same series the model was trained on. Plug readings are change-only, so an idle hour has
   no row at all; it is scored at its carried-forward wattage rather than skipped. Each hour is seen by two consecutive runs, and a detection already written for it (`metadata.hour`) is not written
   again. Plugs whose bundle entry has `"model": None` (cycle appliances — washing machine, dishwasher) are not scored hourly.
4. **Wash-cycle analysis** for plugs with a `program_classifier` (or, in older bundles, `program_benchmarks`) → `wash_cycle_summary`. Details below.
5. **Energy forecast, once a day** — on the first cycle at or after `FORECAST_LOCAL_HOUR` (local time in the bundle's tz): one `ml_forecast_energy` fact per plug plus one for the metered total
   (`device_id` NULL). Details below.

6. **Battery forecast, once a day** — on the first cycle at or after `BATTERY_FORECAST_HOUR_UTC` (default 05, before
   llm-analyst's 06:00 battery run): one `ml_forecast_battery` fact per battery device. No model bundle involved.
   Details below.

7. **Thermal assessment, once a day** — on the first cycle at or after `THERMAL_HOUR_UTC` (default 04) once the local
   night has ended, before llm-analyst's 05:00 room_thermal: one `ml_thermal_room` fact per room. Details below.

Facts are visible via the API, e.g. `GET /facts?fact_type=ml_forecast_energy`.

## Battery Forecasts

A replacement date per device, never an anomaly. Batteries are polled about once a day and report in coarse 2–4 point
steps, so any per-day drain rate is 0 on most days and a whole step on the rest — useless as an anomaly feature, and
misleading when averaged over only the non-zero days (MOTION kitchen read "4%/day, replace in 9 days"; its real rate was
~0.6–1%/day). `src/battery.py` instead fits the level series from `batteries_drain.avg_value`:

- **Current battery only** — a rise of ≥ 10 points starts a new segment (a replacement).
- **Trend fit** — weighted least squares over the segment's last 120 days, weights halving every 21 days.
- **Recent fit** — unweighted over the last 14 days; used instead when it is *steeper* and spans ≥ 3 distinct levels.
  Discharge has a knee (MOTION living: ~90% for two months, then 88 → 2 in five weeks), and the trend fit lags it by
  weeks. Backtest on that knee, at 59%: trend alone said 08-23, the recent fit 06-14, actual 06-05. The 3-level gate
  stops one coarse step after a long plateau (DOOR main 81 → 77) from reading as a cliff.
- **Target 10%**, projected from the latest *reported* level. Under 14 days of segment, a single level, a rising series
  (WS90 is solar-charged) or a slope flatter than 0.01%/day → "no measurable drain", no date.

```
MOTION kitchen (Bucatarie): battery 35%, draining 1.06%/day, replace by 2026-10-27 (~23 days to 10%)
```

Metadata: `issued_for`, `level`, `last_reading`, `segment_start`, `points`, `method` (`trend`/`recent`/null),
`drain_per_day`, `days_remaining`, `replace_by`. llm-analyst (battery prompt + room digests) and the mailer's battery
table read these facts and derive nothing themselves. Idempotent per (UTC day, device).

## Thermal Assessment

`src/thermal.py` (pure) + `run_thermal_assessment` (`src/inference.py`). One `ml_thermal_room` fact per room with an
indoor TEMP sensor, per local day. llm-analyst narrates only the rooms this flags.

**Inputs** — raw change-only `sensor_readings`, sampled by last-observation-carried-forward on a 10-minute grid
(time-weighted; averaging rows weights a value by how often it was *reported*): the median of the room's TEMP sensors
(minus `THERMAL_EXCLUDE_DEVICE_IDS`, default the A/C intake 110), WS90 outdoor temperature, DOOR/WINDOW sensors, the
ingester's Tado `heating`/`target_temp`/`window_open`, and midea-bridge `ac_*` facts paired into running intervals.
Each series is seeded with its last value before the window, so a door closed days ago has a state.

**Overnight heat loss k (1/h)** — Newton cooling, `dT_in/dt = −k·(T_in − T_out)`, measured over local 00:00–06:00 on
*clean* steps only: no heating, no A/C, no opening, each plus a 30-min settle tail. k = total indoor drop ÷ integrated
indoor-outdoor difference, which tolerates 0.1°C quantization better than a slope fit. Needs ≥ 3 clean hours and a mean
difference ≥ 4°C, else `insufficient` (most warm nights). Internal gains bias k low, so it is only ever compared with
the room's own history.

**Flags**
- `cooling_faster` — k above the room's 14-night median by max(3·MAD, 100%), with ≥ 5 baseline nights **and** a
  measured drop ≥ 0.5°C. A quiet night here falls 0.2–0.3°C, so one 0.1°C step moves k by a third; without the drop
  gate the backtest flagged 24 times in 30 nights, with it 5. When ≥ half of the measured rooms (and ≥ 3) flag the same
  night, the flags are dropped and `house_wide` set — that is weather, not a room.
- `heating_demand_up` — heating hours ÷ degree-hours (Σ max(0, setpoint − outdoor)·dt, zone-off setpoints excluded)
  above 1.5× the room's 14-day median. Needs ≥ 10 degree-hours; only exists for Tado rooms.

**Events (24h to 06:00 local)** — `opening_while_heating` (≥ 5 min, Tado heating or A/C in heat mode),
`long_opening` (≥ 15 min, ≥ 5°C indoor-outdoor and ≤ 10°C outdoors — a balcony door open on a mild evening is not
news), `tado_window_open` (valve open-window detection), `ac_heating_conflict` (A/C cooling while the radiator heats,
≥ 10 min). Each carries `device`, `start`, `minutes`, `temp_drop`, `mean_delta_t`.

```
Bucatarie: overnight heat loss 0.016/h (time constant 63 h), usual 0.003/h; losing heat faster than usual
```

Metadata: `issued_for`, `room_name`, `status`, `reason`, `k_per_h`, `tau_h`, `clean_hours`, `mean_delta_t`, `drop_c`,
`k_baseline`, `baseline_nights`, `heating_hours`, `degree_hours`, `demand_index`, `demand_baseline`, `flags`,
`house_wide`, `events`. Baselines are read back from earlier facts (90-day retention, 14 nights used). Idempotent per
(local day, room).

## Energy Forecasts

Each fact covers the next 7 local days and the current calendar month:

```
PLUG fridge: ~14.6 kWh expected over the next 7 days (80% range 13.2–15.0); September on track for ~67 kWh (65.0 so far).
Metered appliances: ~49.2 kWh expected over the next 7 days (80% range 37.6–54.8); September on track for ~239 kWh (231.2 so far).
```

- **Method** per plug comes from the bundle (`energy_forecast.devices[id].method`) — a baseline chosen by backtest in `ml/`. See `ml/README.md` for why it is not a learned regressor.
- **80% range** = forecast + the backtest's 10th/90th percentile error, widened to contain the point. The total's range is dropped on a day when a plug is missing, since it was backtested over the
  full set.
- **Month projection** = measured kWh so far this month (gap-filled; unknown hours are counted in `month_to_date_unknown_hours`, never billed) + a forecast for every remaining day. Issued on the 1st,
  it is a whole-month forecast and reads "October projected at ~N kWh".
- **The total is the sum of the plugs** — "metered appliances", never "the house".
- **Idempotent per (day, device):** a restart or a second cycle writes only what is missing. The total is written last, so its presence means the day is done.

`metadata`: `issued_for`, `method`, `days[{date, kwh}]`, `week_kwh`, `week_p10`, `week_p90`, `month`, `month_to_date_kwh`, `month_to_date_unknown_hours`, `month_projection_kwh`,
`backtest_mae_kwh_day`, `tz`, `model_version`.

## Wash-Cycle Analysis

For the dishwasher and washing machine, each run reads the last 6 hours of raw `power` readings, extracts cycles with `src/cycles.py` (an identical copy of `ml/ml/cycles.py` — carry-forward energy,
heating as minutes above 1 kW, each hold capped at 15 min), and takes the most recent cycle that ended more than 5 minutes ago and has no fact yet. A cycle whose drop-to-idle reading never arrives
is classified once its last reading's 15-minute hold runs out.

`src/programs.py` classifies it:

- **Learned** (`program_classifier`): nearest program centroid in standardised feature space. Within the program's radius → recognised, and the deviation is against that program's *typical*
  (median) energy here. Outside every radius → `unrecognised cycle`, with the nearest program named but not claimed.
- **Benchmarks** (fallback): the hand-measured ranges; a cycle outside all of them is reported unrecognised with the heating-time-nearest program, never as a match.

```
PLUG dishes: Auto 45-65°C — 65 min, 0.813 kWh (+16.1% vs typical 0.700 kWh)
PLUG washing: unrecognised cycle — 18 min, 0.365 kWh, 13 min heating (nearest program: Mixed colors, 40°C, 1200 rpm / Quick wash, 40°C, 1200 rpm)
```

`metadata`: `program_matched` (null when unrecognised), `program_nearest`, `recognised`, `classifier` (`learned` | `benchmarks`), `distance`, `radius`, `duration_min`, `heating_min`, `energy_kwh`,
`energy_expected_kwh`, `energy_typical_kwh` (p10–p90), `energy_deviation_pct` (null when unrecognised), `peak_w`, `cycle_start`, `cycle_end`, `measurement: "carry_forward"`, `model_version`.

**Facts written before 2026-09-30** (no `measurement` key) used the old integrator and under-report energy by 27–43% — their deviations are not comparable with newer facts.

## Model Bundle Format

See [`ml/README.md` § Model bundle format](../ml/README.md#model-bundle-format). Integer keys are devices; `"version"` and `"energy_forecast"` are metadata — count devices with
`isinstance(k, int)`. Old bundles without `sensor_type` are treated as `"interior"`; a bundle without `energy_forecast` produces no forecasts.

**Deploy this service before uploading a bundle that changes shape.** An older ml-analyst cannot score an energy entry whose model is `None`: it raises inside the energy pass, which also skips the
current/voltage/wash-cycle passes for that cycle.

## Training (Offline)

Training runs outside the cluster via `just train`:

```bash
just port-forward        # TimescaleDB :5432 (Pi cluster), Garage S3 :9000 (NAS cluster)
just train --no-upload   # dry run
just train
```

The `ml/` package fetches history (90 days for the Isolation Forests; 180 days of plug energy, extended past the live aggregate from the Parquet archive), trains every model and forecaster selection,
then uploads the bundle to Garage at:

- `ml-models/anomaly/<YYYY-MM-DD>/model.joblib` — versioned snapshot
- `ml-models/anomaly/latest/model.joblib` — pointer used by ml-analyst

Retrain whenever the sensor fleet changes significantly or after ~30 days to refresh baselines.

## Deployment

| Detail | Value |
|--------|-------|
| Namespace | `iot` |
| Node | `rpi5-server` (pinned via `nodeSelector`) |
| Strategy | `Recreate` |
| Image | `mariusstuparu/iot-platform_ml-analyst:latest` |
| Resources | 100m–500m CPU, 256–512 Mi RAM |
| Init container | Waits for TimescaleDB on port 5432 before starting |

Deploy or redeploy:

```bash
just build-deploy ml-analyst
# or just apply the manifest:
kubectl apply -f k8s/ml-analyst.yaml
```

**Note:** The pod will enter `CrashLoopBackOff` if no model bundle exists in Garage. Run `just train` at least once before deploying.

## Environment Variables

All sourced from the `iot-secrets` Kubernetes Secret.

| Variable | Description | Default |
|----------|-------------|---------|
| `POSTGRES_HOST` | TimescaleDB hostname | — |
| `POSTGRES_PORT` | TimescaleDB port | `5432` |
| `POSTGRES_USER` | DB username | — |
| `POSTGRES_PASSWORD` | DB password | — |
| `POSTGRES_DB` | Database name | `iot_sensors` |
| `STORAGE_ENDPOINT` | Garage service address | `192.168.0.150:61900` |
| `STORAGE_BUCKET` | Bucket containing model and cold data | `iot-cold-storage` |
| `STORAGE_ACCESS_KEY` | Garage access key (`STORAGE_ACCESS_KEY`) | — |
| `STORAGE_SECRET_KEY` | Garage secret key (`STORAGE_SECRET_KEY`) | — |
| `STORAGE_SECURE` | Use TLS for Garage | `false` |
| `INFERENCE_INTERVAL_MINUTES` | Cycle frequency in minutes | `30` |
| `ANOMALY_THRESHOLD` | Minimum `abs(score)` to emit a fact | `0.1` |
| `MODELS_PREFIX` | Garage object path for model bundle | `ml-models/anomaly/latest/model.joblib` |
| `FORECAST_LOCAL_HOUR` | Earliest local hour (bundle tz) for the daily energy forecast | `1` |
| `THERMAL_HOUR_UTC` | Earliest UTC hour for the daily thermal assessment | `4` |
| `THERMAL_TZ` | Timezone of the night window (00:00–06:00) | `Europe/Bucharest` |
| `THERMAL_OUTDOOR_DEVICE_ID` | Outdoor temperature device | `90001` |
| `THERMAL_EXCLUDE_DEVICE_IDS` | JSON list of TEMP devices that are not room temperature | `[110]` |

## Observability

```bash
# Follow live logs
just logs ml-analyst

# Check pod health
just status
```

Prometheus metrics on `:9100` (`src/metrics.py`); `ml_forecasts_written_total` counts forecast facts, `ml_wash_cycles_total{recognised}` wash-cycle facts — a rising `recognised="false"`
share means the appliance is running something the classifier has not learned: retrain.

Key log events:

| Event | Meaning |
|-------|---------|
| `model_loaded_from_storage` | Startup model load succeeded |
| `model_refreshed` | Periodic in-memory refresh succeeded |
| `model_refresh_failed` | Refresh failed — running on stale model |
| `anomaly_detection_no_data` | No recent sensor data found |
| `anomaly_detected` | Anomaly written to facts table |
| `anomaly_detection_complete` | Interior inference cycle done |
| `exterior_anomaly_detection_complete` | Exterior inference cycle done |
| `energy_anomaly_detection_complete` | Energy pass done; logs the scored `hour` |
| `energy_forecast_complete` | Daily forecast done (`written` = new facts this run) |
| `wash_cycle_detected` | Cycle classified and written (`program`, `recognised`, `classifier`) |
| `inference_failed` | Unhandled exception in anomaly detection — logged, loop continues |
| `energy_forecast_failed` | Unhandled exception in forecasting — logged, anomaly detection unaffected |

## Dependencies

- **TimescaleDB** — reads `temp_hour_avg`, `exterior_sensors`, `batteries_drain`, `plug_energy_hourly`, `plug_current_hourly`, `plug_voltage_hourly`, raw `sensor_readings` (wash cycles) and
  `devices`; writes to `facts`
- **Garage** — reads the model bundle; no writes
- **`ml/`** — offline training job that produces the model bundle (not a runtime dependency)

## Tests

```bash
uv run pytest ml-analyst/tests
```

Run it on its own, not in one session with `mailer/tests` — both services ship a top-level `src` package.
