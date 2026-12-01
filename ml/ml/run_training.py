from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from datetime import date, timedelta
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    import pandas as pd

    from .fetch import PlugDevice

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.dev.ConsoleRenderer(),
    ],
)

logger = structlog.get_logger()


async def _plug_series(days: int) -> tuple[pd.DataFrame, pd.DataFrame, list[PlugDevice], pd.DataFrame]:
    """Gap-filled hourly watts + daily kWh for every plug, archive-extended to `days`.

    Also returns the archive's raw readings, which cycle extraction reuses.
    """
    import pandas as pd

    from .archive import fetch_archived_plug_readings
    from .config import settings
    from .energy import daily_kwh, gapfill_watts, hourly_from_readings, merge_hourly
    from .fetch import fetch_plug_devices, fetch_plug_energy_hourly

    devices, live = await asyncio.gather(fetch_plug_devices(), fetch_plug_energy_hourly(days))
    start = date.today() - timedelta(days=days)
    # Read the archive up to today, not just up to the live aggregate's first hour:
    # cycle extraction needs raw readings right up to where raw retention begins.
    # merge_hourly discards archived hours the aggregate already covers.
    archived = await asyncio.to_thread(
        fetch_archived_plug_readings, [d.device_id for d in devices], start, date.today()
    )
    hourly = merge_hourly(hourly_from_readings(archived), live)
    # End at local midnight: today is incomplete, and a trailing partial day would
    # only shorten every backtest week by one.
    end = pd.Timestamp.now(tz=settings.energy_tz).normalize().tz_convert("UTC").to_pydatetime()
    watts = gapfill_watts(hourly, end)
    daily = daily_kwh(watts, settings.energy_tz)
    return watts, daily, devices, archived


async def main(upload: bool) -> None:
    from .config import settings
    from .fetch import fetch_exterior_history, fetch_temperature_history, fetch_current_history, fetch_voltage_history
    from .fetch import fetch_plug_power_readings
    from .forecast import fit_forecasters
    from .programs import fit_programs, merge_readings
    from .train import train_models
    from .upload import upload_model

    logger.info("training_starting", days=settings.training_days, energy_days=settings.energy_history_days)

    temp_rows, exterior_rows, current_rows, voltage_rows, plug_series = await asyncio.gather(
        fetch_temperature_history(settings.training_days),
        fetch_exterior_history(settings.training_days),
        fetch_current_history(settings.training_days),
        fetch_voltage_history(settings.training_days),
        _plug_series(settings.energy_history_days),
    )
    plug_watts, plug_daily, plug_devices, archived_readings = plug_series

    if not temp_rows:
        logger.error("no_temperature_data_found")
        sys.exit(1)

    models = train_models(
        temp_rows, exterior_rows, plug_watts, plug_devices, current_rows, voltage_rows
    )
    # Not keyed by device id: ml-analyst reads it by name. Everything that counts
    # devices in the bundle must filter on int keys.
    models["energy_forecast"] = fit_forecasters(
        plug_daily, settings.forecast_backtest_days, settings.energy_tz, models["version"]
    )

    # Cycle appliances (hourly anomaly model switched off) get a learned program
    # classifier instead — see programs.py.
    cycle_devices = {
        k: v.get("program_benchmarks")
        for k, v in models.items()
        if isinstance(k, int) and v.get("sensor_type") == "energy" and v.get("model") is None
    }
    if cycle_devices:
        live_readings = await fetch_plug_power_readings(sorted(cycle_devices))
        readings = merge_readings(archived_readings, live_readings)
        for device_id, classifier in fit_programs(readings, cycle_devices, models["version"]).items():
            models[device_id]["program_classifier"] = classifier

    per_type = Counter(v.get("sensor_type") for k, v in models.items() if isinstance(k, int))
    device_count = sum(per_type.values())
    if device_count == 0:
        logger.error("no_models_trained")
        sys.exit(1)

    if upload:
        upload_model(models)
    else:
        logger.warning("upload_skipped", reason="--no-upload")
    logger.info(
        "training_pipeline_complete",
        version=models["version"],
        device_count=device_count,
        interior_device_count=per_type["interior"],
        exterior_device_count=per_type["exterior"],
        energy_device_count=per_type["energy"],
        current_device_count=per_type["current"],
        voltage_device_count=per_type["voltage"],
        forecast_device_count=len(models["energy_forecast"]["devices"]),
        program_classifier_count=sum(
            1 for k, v in models.items() if isinstance(k, int) and "program_classifier" in v
        ),
        uploaded=upload,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train the ml-analyst model bundle.")
    parser.add_argument(
        "--no-upload",
        action="store_true",
        help="train and report, but do not write the bundle to cold storage",
    )
    args = parser.parse_args()
    asyncio.run(main(upload=not args.no_upload))
