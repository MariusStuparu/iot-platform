from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import cast

import numpy as np
import pandas as pd
import structlog
from sklearn.ensemble import IsolationForest

from .config import settings
from .fetch import CurrentRow, ExteriorRow, PlugDevice, TemperatureRow, VoltageRow

logger = structlog.get_logger()


def _anomaly_model(contamination: float = 0.05) -> IsolationForest:
    """IsolationForest with the settings shared by every model we train.

    scikit-learn ships no py.typed, so pyright infers parameter types from its
    source — and reads `contamination: str` off the unannotated
    `contamination="auto"` default. The parameter accepts "'auto' or float" per
    its own docstring, so the suppression is on that inference, not on the call.
    """
    return IsolationForest(
        contamination=contamination,  # pyright: ignore[reportArgumentType]
        n_estimators=100,
        random_state=42,
    )

# A plug that draws power in fewer than this share of its hours is a *cycle*
# appliance (washing machine, dishwasher): trained on its gap-filled hours, an
# IsolationForest learns "idle" and flags every normal run — measured 2026-09-30 at
# 20 of 64 active washing-machine hours over 30 days. Its unit of anomaly is the
# cycle (ml-analyst's wash-cycle analysis), so hourly scoring is switched off.
_ACTIVE_WATTS = 20.0  # same threshold as ml-analyst's cycle detector
_MIN_ACTIVE_SHARE = 0.10

# Known program benchmarks per device_id (washing machine, dishwasher, etc.).
# These are embedded in the model bundle so inference can classify cycles
# without hardcoded device IDs.
# heating_range/duration_range/energy_range are (min, max) inclusive bounds.
# Device 193 (washing machine) measured 2026-04-24/25.
# Device 61 (dishwasher) measured 2026-05-02/03/07.
_DEVICE_PROGRAM_BENCHMARKS: dict[int, list[dict]] = {
    193: [
        {
            "name": "Mixed colors, 40°C, 1200 rpm",
            "heating_range": (11, 15),
            "duration_range": (50, 115),
            "energy_range": (0.38, 0.58),
            "energy_expected": 0.481,
        },
        {
            "name": "Dark colors, 30°C, 1200 rpm",
            "heating_range": (3, 6),
            "duration_range": (80, 100),
            "energy_range": (0.15, 0.25),
            "energy_expected": 0.198,
        },
        {
            "name": "Quick wash, 40°C, 1200 rpm",
            "heating_range": (10, 14),
            "duration_range": (40, 50),
            "energy_range": (0.30, 0.45),
            "energy_expected": 0.382,
        },
        {
            "name": "Cotton, 60°C, 1200 rpm",
            "heating_range": (24, 30),
            "duration_range": (85, 115),
            "energy_range": (0.80, 1.10),
            "energy_expected": 0.915,
        },
    ],
    61: [
        {
            "name": "Auto 45-65°C",
            "heating_range": (17, 26),
            "duration_range": (60, 90),
            "energy_range": (0.60, 0.87),
            "energy_expected": 0.734,
        },
        {
            "name": "Quick 1 hour",
            "heating_range": (24, 36),
            "duration_range": (38, 55),
            "energy_range": (0.75, 1.05),
            "energy_expected": 0.912,
        },
        {
            "name": "All wash + fast end",
            "heating_range": (30, 43),
            "duration_range": (95, 118),
            "energy_range": (1.05, 1.45),
            "energy_expected": 1.250,
        },
        {
            "name": "Eco 50°C",
            "heating_range": (24, 36),
            "duration_range": (118, 160),
            "energy_range": (0.88, 1.25),
            "energy_expected": 1.070,
        },
    ],
}


def train_models(
    temp_rows: list[TemperatureRow],
    exterior_rows: list[ExteriorRow],
    plug_watts: pd.DataFrame | None = None,
    plug_devices: list[PlugDevice] | None = None,
    current_rows: list[CurrentRow] | None = None,
    voltage_rows: list[VoltageRow] | None = None,
) -> dict:
    version = date.today().isoformat()

    # Build exterior temp lookup: ISO hour string -> avg_value
    exterior_by_hour: dict[str, float] = {
        r.hour.isoformat(): r.avg_value for r in exterior_rows
    }

    # Group rows by device_id
    by_device: dict[int, list[TemperatureRow]] = defaultdict(list)
    for row in temp_rows:
        by_device[row.device_id].append(row)

    models: dict = {"version": version}

    for device_id, rows in by_device.items():
        if len(rows) < settings.min_rows_per_device:
            logger.warning(
                "skipping_device_insufficient_data",
                device_id=device_id,
                row_count=len(rows),
                min_required=settings.min_rows_per_device,
            )
            continue

        device_name = rows[0].device_name
        room_name = rows[0].room_name

        features = []
        for r in rows:
            ext = exterior_by_hour.get(r.hour.isoformat())
            row_features = [
                r.avg_value,
                r.min_value,
                r.max_value,
                float(r.hour.hour),       # hour_of_day
                float(r.hour.weekday()),  # day_of_week
            ]
            if ext is not None:
                row_features.append(ext)
            else:
                row_features.append(float("nan"))
            features.append(row_features)

        X = np.array(features, dtype=np.float64)

        # Replace NaN exterior temps with column mean
        col_mean = np.nanmean(X[:, 5])
        if not np.isnan(col_mean):
            nan_mask = np.isnan(X[:, 5])
            X[nan_mask, 5] = col_mean
        else:
            # All exterior values missing — drop the feature column
            X = X[:, :5]

        clf = _anomaly_model()
        clf.fit(X)

        models[device_id] = {
            "model": clf,
            "device_name": device_name,
            "room_name": room_name,
            "sensor_type": "interior",
            "feature_count": X.shape[1],
            "training_rows": len(rows),
            "exterior_temp_mean": float(col_mean) if X.shape[1] == 6 else None,
        }
        logger.info(
            "model_trained",
            device_id=device_id,
            device_name=device_name,
            room_name=room_name,
            training_rows=len(rows),
            features=X.shape[1],
        )

    # Train per-device exterior models (3 features: avg_value, hour_of_day, day_of_week)
    by_exterior_device: dict[int, list[ExteriorRow]] = defaultdict(list)
    for row in exterior_rows:
        by_exterior_device[row.device_id].append(row)

    for device_id, rows in by_exterior_device.items():
        if len(rows) < settings.min_rows_per_device:
            logger.warning(
                "skipping_device_insufficient_data",
                device_id=device_id,
                row_count=len(rows),
                min_required=settings.min_rows_per_device,
            )
            continue

        device_name = rows[0].device_name

        features = [
            [r.avg_value, float(r.hour.hour), float(r.hour.weekday())]
            for r in rows
        ]
        X = np.array(features, dtype=np.float64)

        clf = _anomaly_model()
        clf.fit(X)

        models[device_id] = {
            "model": clf,
            "device_name": device_name,
            "sensor_type": "exterior",
            "feature_count": 3,
            "training_rows": len(rows),
        }
        logger.info(
            "model_trained",
            device_id=device_id,
            device_name=device_name,
            training_rows=len(rows),
            features=3,
        )

    # Train per-device energy models (3 features: watts, hour_of_day, day_of_week).
    # `watts` is the gap-filled hourly series (energy.gapfill_watts), not
    # plug_power_hourly's avg_power: under change-only ingestion the latter has no
    # row for an idle hour, so a model fit on it barely sees normal idle behaviour.
    # Unknown hours (NaN — plug offline past the carry cap) are left out.
    if plug_watts is not None and not plug_watts.empty:
        names = {d.device_id: d for d in plug_devices or []}
        since = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=settings.training_days)
        recent = plug_watts[(plug_watts["hour"] >= since) & plug_watts["watts"].notna()]

        for key, group in recent.groupby("device_id"):
            device_id = int(key)  # pyright: ignore[reportArgumentType]
            rows = cast(pd.DataFrame, group)
            if len(rows) < settings.min_rows_per_device:
                logger.warning(
                    "skipping_device_insufficient_data",
                    device_id=device_id,
                    row_count=len(rows),
                    min_required=settings.min_rows_per_device,
                )
                continue

            device = names.get(device_id)
            device_name = device.device_name if device else f"device {device_id}"
            room_name = device.room_name if device else ""

            X = np.column_stack(
                [
                    rows["watts"].to_numpy(dtype=np.float64),
                    np.array([t.hour for t in rows["hour"]], dtype=np.float64),
                    np.array([t.weekday() for t in rows["hour"]], dtype=np.float64),
                ]
            )

            active_share = float(np.mean(X[:, 0] > _ACTIVE_WATTS))
            clf: IsolationForest | None = None
            if active_share >= _MIN_ACTIVE_SHARE:
                clf = _anomaly_model()
                clf.fit(X)
            else:
                logger.info(
                    "hourly_anomaly_disabled",
                    device_id=device_id,
                    device_name=device_name,
                    active_share=round(active_share, 3),
                    min_active_share=_MIN_ACTIVE_SHARE,
                )

            # The entry is kept even without a model: it also carries the program
            # benchmarks the wash-cycle analysis reads.
            models[device_id] = {
                "model": clf,
                "device_name": device_name,
                "room_name": room_name,
                "sensor_type": "energy",
                "feature_count": 3,
                "feature_source": "gapfilled_watts",
                "active_share": active_share,
                "training_rows": len(rows),
                "reported_rows": int(rows["reported"].to_numpy().sum()),
                "program_benchmarks": _DEVICE_PROGRAM_BENCHMARKS.get(device_id),
            }
            logger.info(
                "model_trained",
                device_id=device_id,
                device_name=device_name,
                room_name=room_name,
                training_rows=len(rows),
                reported_rows=int(rows["reported"].to_numpy().sum()),
                features=3,
            )

    # Train per-device current models (3 features: avg_current, hour_of_day, day_of_week)
    if current_rows:
        by_current_device: dict[int, list[CurrentRow]] = defaultdict(list)
        for row in current_rows:
            by_current_device[row.device_id].append(row)

        for device_id, rows in by_current_device.items():
            if len(rows) < settings.min_rows_per_device:
                logger.warning(
                    "skipping_device_insufficient_data",
                    device_id=device_id,
                    row_count=len(rows),
                    min_required=settings.min_rows_per_device,
                )
                continue

            device_name = rows[0].device_name
            room_name = rows[0].room_name
            features = [
                [r.avg_current, float(r.hour.hour), float(r.hour.weekday())]
                for r in rows
            ]
            X = np.array(features, dtype=np.float64)
            clf = _anomaly_model()
            clf.fit(X)
            models[device_id] = {
                "model": clf,
                "device_name": device_name,
                "room_name": room_name,
                "sensor_type": "current",
                "feature_count": 3,
                "training_rows": len(rows),
            }
            logger.info(
                "model_trained",
                device_id=device_id,
                device_name=device_name,
                room_name=room_name,
                training_rows=len(rows),
                features=3,
            )

    # Train per-device voltage models (3 features: avg_voltage, hour_of_day, day_of_week)
    if voltage_rows:
        by_voltage_device: dict[int, list[VoltageRow]] = defaultdict(list)
        for row in voltage_rows:
            by_voltage_device[row.device_id].append(row)

        for device_id, rows in by_voltage_device.items():
            if len(rows) < settings.min_rows_per_device:
                logger.warning(
                    "skipping_device_insufficient_data",
                    device_id=device_id,
                    row_count=len(rows),
                    min_required=settings.min_rows_per_device,
                )
                continue

            device_name = rows[0].device_name
            room_name = rows[0].room_name
            features = [
                [r.avg_voltage, float(r.hour.hour), float(r.hour.weekday())]
                for r in rows
            ]
            X = np.array(features, dtype=np.float64)
            clf = _anomaly_model()
            clf.fit(X)
            models[device_id] = {
                "model": clf,
                "device_name": device_name,
                "room_name": room_name,
                "sensor_type": "voltage",
                "feature_count": 3,
                "training_rows": len(rows),
            }
            logger.info(
                "model_trained",
                device_id=device_id,
                device_name=device_name,
                room_name=room_name,
                training_rows=len(rows),
                features=3,
            )

    interior_count = sum(
        1 for k, v in models.items()
        if k != "version" and v.get("sensor_type") == "interior"
    )
    exterior_count = sum(
        1 for k, v in models.items()
        if k != "version" and v.get("sensor_type") == "exterior"
    )
    energy_count = sum(
        1 for k, v in models.items()
        if k != "version" and v.get("sensor_type") == "energy"
    )
    current_count = sum(
        1 for k, v in models.items()
        if k != "version" and v.get("sensor_type") == "current"
    )
    voltage_count = sum(
        1 for k, v in models.items()
        if k != "version" and v.get("sensor_type") == "voltage"
    )
    logger.info(
        "training_complete",
        interior_device_count=interior_count,
        exterior_device_count=exterior_count,
        energy_device_count=energy_count,
        current_device_count=current_count,
        voltage_device_count=voltage_count,
        version=version,
    )
    return models
