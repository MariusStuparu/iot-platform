from __future__ import annotations

from prometheus_client import Counter, Histogram

inference_cycles_total = Counter(
    "ml_inference_cycles_total",
    "Completed anomaly detection inference cycles",
)
anomalies_detected_total = Counter(
    "ml_anomalies_detected_total",
    "Anomaly facts written to DB",
    ["fact_type"],  # "ml_anomaly_temp", "ml_anomaly_energy", ...
)
inference_duration_seconds = Histogram(
    "ml_inference_duration_seconds",
    "Wall time for a full inference cycle",
)
points_scored_total = Counter(
    "ml_points_scored_total",
    "Individual data points evaluated by the model",
)
model_refresh_total = Counter(
    "ml_model_refresh_total",
    "Successful model bundle refreshes from cold storage",
)
model_refresh_failures_total = Counter(
    "ml_model_refresh_failures_total",
    "Failed model bundle refresh attempts",
)
inference_errors_total = Counter(
    "ml_inference_errors_total",
    "Unhandled errors in the inference cycle",
)
forecasts_written_total = Counter(
    "ml_forecasts_written_total",
    "ml_forecast_energy facts written (per plug + the metered total)",
)
battery_forecasts_written_total = Counter(
    "ml_battery_forecasts_written_total",
    "ml_forecast_battery facts written (one per battery device per day)",
)
wash_cycles_total = Counter(
    "ml_wash_cycles_total",
    "wash_cycle_summary facts written, by whether the program was recognised",
    ["recognised"],  # "true" | "false"
)
thermal_assessments_total = Counter(
    "ml_thermal_assessments_total",
    "ml_thermal_room facts written, by status",
    ["status"],  # "ok" | "insufficient" | "no_data"
)
