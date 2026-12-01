from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from datetime import time as dt_time
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import structlog

from . import metrics
from .config import settings
from .db import (
    CurrentPoint,
    ExteriorPoint,
    TemperaturePoint,
    VoltagePoint,
    AcFact,
    ThermalReading,
    WashReading,
    fetch_ac_facts,
    fetch_latest_wash_fact_time,
    fetch_battery_levels,
    fetch_issued_battery_forecasts,
    fetch_device_names,
    fetch_energy_anomaly_devices,
    fetch_issued_forecasts,
    fetch_plug_energy_hourly,
    fetch_recent_current,
    fetch_recent_exterior,
    fetch_recent_temperatures,
    fetch_recent_voltage,
    fetch_thermal_history,
    fetch_thermal_readings,
    fetch_wash_readings,
    insert_fact,
)
from .battery import WINDOW_DAYS, BatteryForecast, forecast_battery
from .battery import describe as describe_battery
from .cycles import Cycle, extract_cycles
from .energy import EnergyForecast, build_forecasts, describe, gapfill_watts
from .programs import classify
from .thermal import (
    BASELINE_NIGHTS,
    RoomInputs,
    ac_intervals,
    assess_room,
    day_window,
    suppress_house_wide,
)
from .thermal import describe as describe_thermal
from .programs import describe as describe_cycle

if TYPE_CHECKING:
    from .db import DBConnection

logger = structlog.get_logger()


# Cycles must have ended this long ago before they are classified, so a pause
# mid-program is not mistaken for the end of one.
_CYCLE_ENDED_SECONDS = 300.0
# Enough history to hold the longest program (dishwasher Eco, ~160 min) plus the
# reading before it started, with room for a delayed run.
_CYCLE_LOOKBACK_HOURS = 6


def _latest_completed_cycle(
    readings: list[WashReading],
    since: datetime | None,
    now: datetime,
) -> Cycle | None:
    """The most recent cycle that has ended and has no fact yet.

    An unclosed cycle (no drop-to-idle reading seen) holds its last reading until
    `now`, capped at MAX_HOLD_SECONDS — so its end stops moving once the cap is
    reached and it is classified then, instead of never.
    """
    cycles = extract_cycles([r.time for r in readings], [r.power_w for r in readings], now=now)
    for cycle in reversed(cycles):
        if (now - cycle.end).total_seconds() < _CYCLE_ENDED_SECONDS:
            continue  # may still be running
        if since and cycle.end <= since:
            return None  # the latest finished cycle already has its fact
        return cycle
    return None


async def _run_wash_cycle_analysis(
    conn: DBConnection,
    device_id: int,
    entry: dict,
    version: str,
) -> None:
    last_fact_time = await fetch_latest_wash_fact_time(conn, device_id)
    readings = await fetch_wash_readings(conn, device_id, hours=_CYCLE_LOOKBACK_HOURS)
    cycle = _latest_completed_cycle(readings, since=last_fact_time, now=datetime.now(timezone.utc))
    if cycle is None:
        return
    match = classify(cycle, entry)
    if match is None:
        return

    device_name = entry.get("device_name", f"device {device_id}")
    deviation_pct = match.deviation(cycle.energy_kwh) if match.recognised else None
    await insert_fact(
        conn,
        fact_type="wash_cycle_summary",
        description=describe_cycle(device_name, cycle, match),
        metadata={
            "device_id": device_id,
            "program_matched": match.name if match.recognised else None,
            "program_nearest": match.name,
            "recognised": match.recognised,
            "classifier": match.source,
            "distance": match.distance,
            "radius": match.radius,
            "duration_min": round(cycle.duration_min, 1),
            "heating_min": round(cycle.heating_min, 1),
            "energy_kwh": round(cycle.energy_kwh, 4),
            "energy_expected_kwh": match.expected_kwh,
            "energy_typical_kwh": list(match.typical_kwh) if match.typical_kwh else None,
            "energy_deviation_pct": deviation_pct,
            "peak_w": cycle.peak_w,
            "cycle_start": cycle.start.isoformat(),
            "cycle_end": cycle.end.isoformat(),
            "measurement": "carry_forward",
            "model_version": version,
        },
        device_id=device_id,
    )
    metrics.wash_cycles_total.labels(recognised=str(match.recognised).lower()).inc()
    logger.info(
        "wash_cycle_detected",
        device_id=device_id,
        program=match.name,
        recognised=match.recognised,
        classifier=match.source,
        duration_min=round(cycle.duration_min, 1),
        heating_min=round(cycle.heating_min, 1),
        energy_kwh=round(cycle.energy_kwh, 4),
        deviation_pct=deviation_pct,
    )


# How far back to read plug_energy_hourly when scoring one hour: past the 24h carry
# cap, so a plug silent for longer is still resolved (idle carry or unknown).
_ENERGY_LOOKBACK_HOURS = 72


async def _run_energy_anomaly_detection(
    conn: DBConnection,
    models: dict,
    version: str,
) -> None:
    """Score each plug's last *complete* hour on the gap-filled watts series.

    The model was trained on that series (ml/ml/energy.py), so an idle hour — which
    has no row at all under change-only ingestion — is scored at its carried wattage
    instead of being skipped. The still-filling current hour is never scored: its
    average moves until the hour ends. Each hour is seen by two consecutive 30-min
    runs, so a detection already written for it is not written again.
    """
    entries = {
        device_id: entry
        for device_id, entry in models.items()
        if isinstance(device_id, int)
        and entry.get("sensor_type") == "energy"
        and entry.get("model") is not None  # None: cycle appliance, hourly scoring off
    }
    if not entries:
        return

    target = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    hourly = await fetch_plug_energy_hourly(conn, target - timedelta(hours=_ENERGY_LOOKBACK_HOURS))
    watts = gapfill_watts(hourly, target + timedelta(hours=1))
    at_target = watts[(watts["hour"] == pd.Timestamp(target)) & watts["watts"].notna()]
    already = await fetch_energy_anomaly_devices(conn, target)

    energy_anomalies = 0
    for raw_id, raw_watts, raw_reported in zip(at_target["device_id"], at_target["watts"], at_target["reported"]):
        device_id = int(raw_id)
        reported = bool(raw_reported)
        entry = entries.get(device_id)
        if entry is None or device_id in already:
            continue

        clf = entry["model"]
        device_name = entry["device_name"]
        room_name = entry.get("room_name", "")
        value = float(raw_watts)

        X = np.array([[value, float(target.hour), float(target.weekday())]], dtype=np.float64)
        score = float(clf.decision_function(X)[0])
        prediction = int(clf.predict(X)[0])

        if prediction == -1 and score < -settings.anomaly_threshold:
            source = "reported" if reported else "carried"
            description = (
                f"{device_name} ({room_name}): energy anomaly detected "
                f"{value:.1f}W at {target:%H}:00 UTC ({source}) score={score:.3f}"
            )
            await insert_fact(
                conn,
                fact_type="ml_anomaly_energy",
                description=description,
                metadata={
                    "device_id": device_id,
                    "hour": target.isoformat(),
                    "watts": value,
                    "reported": reported,
                    "score": score,
                    "model_version": version,
                },
                device_id=device_id,
            )
            metrics.anomalies_detected_total.labels(fact_type="ml_anomaly_energy").inc()
            energy_anomalies += 1
            logger.info(
                "anomaly_detected",
                device_id=device_id,
                device_name=device_name,
                watts=value,
                reported=reported,
                score=score,
            )

    metrics.points_scored_total.inc(len(at_target))
    logger.info(
        "energy_anomaly_detection_complete",
        hour=target.isoformat(),
        points_checked=len(at_target),
        anomalies_found=energy_anomalies,
        model_version=version,
    )


def _forecast_metadata(f: EnergyForecast, tz: str, version: str) -> dict:
    return {
        "device_id": f.device_id,
        "issued_for": f.issued_for.isoformat(),
        "method": f.method,
        "days": [{"date": d.isoformat(), "kwh": round(k, 3)} for d, k in f.days],
        "week_kwh": round(f.week_kwh, 3),
        "week_p10": round(f.week_range[0], 3) if f.week_range else None,
        "week_p90": round(f.week_range[1], 3) if f.week_range else None,
        "month": f.month.strftime("%Y-%m"),
        "month_to_date_kwh": round(f.month_to_date_kwh, 3),
        "month_to_date_unknown_hours": f.month_to_date_unknown_hours,
        "month_projection_kwh": round(f.month_projection_kwh, 3),
        "backtest_mae_kwh_day": f.backtest_mae,
        "tz": tz,
        "model_version": version,
    }


async def run_energy_forecast(
    conn: DBConnection,
    models: dict,
) -> None:
    """Once per local day: 7-day and month-end kWh forecasts per plug + the total.

    Runs on the first cycle at or after FORECAST_LOCAL_HOUR, so yesterday is a
    complete day in plug_energy_hourly. Idempotent per (day, device): a restart or a
    second cycle only writes what is missing.
    """
    config = models.get("energy_forecast")
    if not config or not config.get("devices"):
        return

    tz: str = config["tz"]
    zone = ZoneInfo(tz)
    now_local = datetime.now(zone)
    if now_local.hour < settings.forecast_local_hour:
        return
    issue_day = now_local.date()

    issued = await fetch_issued_forecasts(conn, issue_day)
    if None in issued:  # the total is written last — its presence means done
        return

    _start = time.monotonic()
    day_start = datetime.combine(issue_day, dt_time.min, tzinfo=zone).astimezone(timezone.utc)
    month_start = datetime.combine(issue_day.replace(day=1), dt_time.min, tzinfo=zone).astimezone(timezone.utc)
    # dow4 reads four weeks back; mean28 needs 28 days; the month-to-date needs the
    # month start. A few extra days seed the carry-forward at the window edge.
    since = min(day_start - timedelta(days=35), month_start) - timedelta(days=3)
    hourly = await fetch_plug_energy_hourly(conn, since)
    # Ends at local midnight, so yesterday — the forecast origin — is complete.
    watts = gapfill_watts(hourly, day_start)
    forecasts = build_forecasts(watts, issue_day, config)

    names = await fetch_device_names(conn, [f.device_id for f in forecasts if f.device_id is not None])
    version = config.get("version", models.get("version", "unknown"))
    written = 0
    for f in forecasts:
        if f.device_id in issued:
            continue
        name = names.get(f.device_id, f"device {f.device_id}") if f.device_id is not None else "Metered appliances"
        await insert_fact(
            conn,
            fact_type="ml_forecast_energy",
            description=describe(f, name),
            metadata=_forecast_metadata(f, tz, version),
            device_id=f.device_id,
        )
        written += 1

    metrics.forecasts_written_total.inc(written)
    logger.info(
        "energy_forecast_complete",
        issued_for=issue_day.isoformat(),
        forecasts=len(forecasts),
        written=written,
        duration_s=round(time.monotonic() - _start, 2),
    )


def _battery_metadata(f: BatteryForecast, issued_for: date) -> dict:
    return {
        "device_id": f.device_id,
        "issued_for": issued_for.isoformat(),
        "level": round(f.level, 1),
        "last_reading": f.last_reading.isoformat(),
        "segment_start": f.segment_start.isoformat(),
        "points": f.points,
        "method": f.method,
        "drain_per_day": round(-f.slope_per_day, 3) if f.slope_per_day is not None else None,
        "days_remaining": round(f.days_remaining, 1) if f.days_remaining is not None else None,
        "replace_by": f.replace_by.isoformat() if f.replace_by else None,
    }


async def run_battery_forecast(conn: DBConnection) -> None:
    """Once per UTC day: an ml_forecast_battery fact per battery device.

    Runs on the first cycle at or after BATTERY_FORECAST_HOUR_UTC — after the ingester's
    16:00 HC3 poll has landed the previous day's level, before llm-analyst's 06:00 battery
    analysis reads the result. Idempotent per (day, device), like run_energy_forecast.
    No model bundle: the fit is per-device and cheap, so it runs on the live series.
    """
    now = datetime.now(timezone.utc)
    if now.hour < settings.battery_forecast_hour_utc:
        return
    today = now.date()
    issued = await fetch_issued_battery_forecasts(conn, today)

    _start = time.monotonic()
    # Two windows of history: enough to find the last replacement before the fit window.
    points = await fetch_battery_levels(conn, days=2 * WINDOW_DAYS)
    by_device: dict[int, list] = {}
    for p in points:
        by_device.setdefault(p.device_id, []).append(p)

    written = 0
    for device_id, series in by_device.items():
        if device_id in issued:
            continue
        f = forecast_battery(device_id, [p.day for p in series], [p.level for p in series], today)
        if f is None:
            continue
        latest = series[-1]  # newest name/room wins over pre-rename rows
        await insert_fact(
            conn,
            fact_type="ml_forecast_battery",
            description=describe_battery(f, latest.device_name, latest.room_name),
            metadata=_battery_metadata(f, today),
            device_id=device_id,
        )
        written += 1

    metrics.battery_forecasts_written_total.inc(written)
    logger.info(
        "battery_forecast_complete",
        issued_for=today.isoformat(),
        devices=len(by_device),
        written=written,
        duration_s=round(time.monotonic() - _start, 2),
    )


async def run_anomaly_detection(
    conn: DBConnection,
    models: dict,
) -> None:
    _start = time.monotonic()
    points = await fetch_recent_temperatures(conn, hours=1)
    if not points:
        logger.info("anomaly_detection_no_data")
        return

    version = models.get("version", "unknown")
    anomalies_found = 0

    # Take the latest point per device
    latest_by_device: dict[int, TemperaturePoint] = {}
    for p in points:
        latest_by_device[p.device_id] = p

    for device_id, point in latest_by_device.items():
        entry = models.get(device_id)
        if entry is None:
            continue
        if entry.get("sensor_type", "interior") != "interior":
            continue

        clf = entry["model"]
        device_name = entry["device_name"]
        room_name = entry["room_name"]
        feature_count = entry["feature_count"]

        features = [
            point.avg_value,
            point.min_value,
            point.max_value,
            float(point.hour.hour),      # hour_of_day
            float(point.hour.weekday()), # day_of_week
        ]
        if feature_count == 6:
            # Use training mean as fallback — exterior temp not fetched at inference time
            ext_mean = entry.get("exterior_temp_mean") or 0.0
            features.append(ext_mean)

        X = np.array([features], dtype=np.float64)
        score = float(clf.decision_function(X)[0])
        prediction = int(clf.predict(X)[0])

        if prediction == -1 and score < -settings.anomaly_threshold:
            description = (
                f"{device_name} ({room_name}): temperature anomaly detected "
                f"avg={point.avg_value:.1f}°C score={score:.3f}"
            )
            await insert_fact(
                conn,
                fact_type="ml_anomaly_temp",
                description=description,
                metadata={
                    "device_id": device_id,
                    "avg_value": point.avg_value,
                    "score": score,
                    "model_version": version,
                },
                device_id=device_id,
            )
            metrics.anomalies_detected_total.labels(fact_type="ml_anomaly_temp").inc()
            anomalies_found += 1
            logger.info(
                "anomaly_detected",
                device_id=device_id,
                device_name=device_name,
                avg_value=point.avg_value,
                score=score,
            )

    metrics.points_scored_total.inc(len(latest_by_device))
    logger.info(
        "anomaly_detection_complete",
        points_checked=len(latest_by_device),
        anomalies_found=anomalies_found,
        model_version=version,
    )

    # Exterior sensor anomaly detection
    exterior_points = await fetch_recent_exterior(conn, hours=1)
    latest_exterior: dict[int, ExteriorPoint] = {}
    for p in exterior_points:
        latest_exterior[p.device_id] = p

    exterior_anomalies = 0
    for device_id, point in latest_exterior.items():
        entry = models.get(device_id)
        if entry is None:
            continue
        if entry.get("sensor_type") != "exterior":
            continue

        clf = entry["model"]
        device_name = entry["device_name"]

        X = np.array(
            [[point.avg_value, float(point.hour.hour), float(point.hour.weekday())]],
            dtype=np.float64,
        )
        score = float(clf.decision_function(X)[0])
        prediction = int(clf.predict(X)[0])

        if prediction == -1 and score < -settings.anomaly_threshold:
            description = (
                f"{device_name}: exterior sensor anomaly detected "
                f"avg={point.avg_value:.1f} score={score:.3f}"
            )
            await insert_fact(
                conn,
                fact_type="ml_anomaly_temp",
                description=description,
                metadata={
                    "device_id": device_id,
                    "avg_value": point.avg_value,
                    "score": score,
                    "model_version": version,
                },
                device_id=device_id,
            )
            metrics.anomalies_detected_total.labels(fact_type="ml_anomaly_temp").inc()
            exterior_anomalies += 1
            logger.info(
                "anomaly_detected",
                device_id=device_id,
                device_name=device_name,
                avg_value=point.avg_value,
                score=score,
            )

    metrics.points_scored_total.inc(len(latest_exterior))
    logger.info(
        "exterior_anomaly_detection_complete",
        points_checked=len(latest_exterior),
        anomalies_found=exterior_anomalies,
        model_version=version,
    )

    await _run_energy_anomaly_detection(conn, models, version)

    # Current (Ampere) anomaly detection
    current_points = await fetch_recent_current(conn, hours=1)
    latest_current: dict[int, CurrentPoint] = {}
    for p in current_points:
        latest_current[p.device_id] = p

    current_anomalies = 0
    for device_id, point in latest_current.items():
        entry = models.get(device_id)
        if entry is None:
            continue
        if entry.get("sensor_type") != "current":
            continue

        clf = entry["model"]
        device_name = entry["device_name"]
        room_name = entry.get("room_name", "")

        X = np.array(
            [[point.avg_current, float(point.hour.hour), float(point.hour.weekday())]],
            dtype=np.float64,
        )
        score = float(clf.decision_function(X)[0])
        prediction = int(clf.predict(X)[0])

        if prediction == -1 and score < -settings.anomaly_threshold:
            description = (
                f"{device_name} ({room_name}): current anomaly detected "
                f"avg_current={point.avg_current:.2f}A score={score:.3f}"
            )
            await insert_fact(
                conn,
                fact_type="ml_anomaly_current",
                description=description,
                metadata={
                    "device_id": device_id,
                    "avg_current": point.avg_current,
                    "score": score,
                    "model_version": version,
                },
                device_id=device_id,
            )
            metrics.anomalies_detected_total.labels(fact_type="ml_anomaly_current").inc()
            current_anomalies += 1
            logger.info(
                "anomaly_detected",
                device_id=device_id,
                device_name=device_name,
                avg_current=point.avg_current,
                score=score,
            )

    metrics.points_scored_total.inc(len(latest_current))
    logger.info(
        "current_anomaly_detection_complete",
        points_checked=len(latest_current),
        anomalies_found=current_anomalies,
        model_version=version,
    )

    # Voltage anomaly detection
    voltage_points = await fetch_recent_voltage(conn, hours=1)
    latest_voltage: dict[int, VoltagePoint] = {}
    for p in voltage_points:
        latest_voltage[p.device_id] = p

    voltage_anomalies = 0
    for device_id, point in latest_voltage.items():
        entry = models.get(device_id)
        if entry is None:
            continue
        if entry.get("sensor_type") != "voltage":
            continue

        clf = entry["model"]
        device_name = entry["device_name"]
        room_name = entry.get("room_name", "")

        X = np.array(
            [[point.avg_voltage, float(point.hour.hour), float(point.hour.weekday())]],
            dtype=np.float64,
        )
        score = float(clf.decision_function(X)[0])
        prediction = int(clf.predict(X)[0])

        if prediction == -1 and score < -settings.anomaly_threshold:
            description = (
                f"{device_name} ({room_name}): voltage anomaly detected "
                f"avg_voltage={point.avg_voltage:.1f}V score={score:.3f}"
            )
            await insert_fact(
                conn,
                fact_type="ml_anomaly_voltage",
                description=description,
                metadata={
                    "device_id": device_id,
                    "avg_voltage": point.avg_voltage,
                    "score": score,
                    "model_version": version,
                },
                device_id=device_id,
            )
            metrics.anomalies_detected_total.labels(fact_type="ml_anomaly_voltage").inc()
            voltage_anomalies += 1
            logger.info(
                "anomaly_detected",
                device_id=device_id,
                device_name=device_name,
                avg_voltage=point.avg_voltage,
                score=score,
            )

    metrics.points_scored_total.inc(len(latest_voltage))
    logger.info(
        "voltage_anomaly_detection_complete",
        points_checked=len(latest_voltage),
        anomalies_found=voltage_anomalies,
        model_version=version,
    )

    # Cycle analysis for devices with known program benchmarks (embedded in model bundle)
    for device_id, entry in models.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("sensor_type") == "energy" and (
            entry.get("program_classifier") or entry.get("program_benchmarks")
        ):
            await _run_wash_cycle_analysis(conn, device_id, entry, version)

    metrics.inference_cycles_total.inc()
    metrics.inference_duration_seconds.observe(time.monotonic() - _start)


def build_thermal_inputs(
    readings: list[ThermalReading],
    ac_facts: list[AcFact],
    outdoor_device_id: int,
    exclude_device_ids: set[int],
    end: datetime,
) -> list[RoomInputs]:
    """Group raw readings into one RoomInputs per room that has an indoor TEMP sensor.

    DOOR/WINDOW `value` and Tado `window_open` are "true"/"false" text; everything else is
    numeric. Tado THERMO devices and the Midea A/C are tied to a room by `room_name`, which
    the ingester's TADO_ZONES and HC3 both set to the HC3 room.
    """
    outdoor: list[tuple[datetime, float]] = []
    temps: dict[str, dict[int, list[tuple[datetime, float]]]] = {}
    openings: dict[str, dict[str, list[tuple[datetime, bool]]]] = {}
    heating: dict[str, list[tuple[datetime, float]]] = {}
    target: dict[str, list[tuple[datetime, float]]] = {}
    tado_window: dict[str, list[tuple[datetime, bool]]] = {}

    for r in readings:
        room = r.room_name or ""
        if r.device_id == outdoor_device_id:
            if r.value_num is not None:
                outdoor.append((r.time, r.value_num))
        elif r.device_type == "TEMP":
            if r.device_id not in exclude_device_ids and r.value_num is not None:
                temps.setdefault(room, {}).setdefault(r.device_id, []).append((r.time, r.value_num))
        elif r.device_type in ("DOOR", "WINDOW"):
            openings.setdefault(room, {}).setdefault(r.device_name, []).append(
                (r.time, r.value_text == "true")
            )
        elif r.device_type == "THERMO":
            if r.property == "window_open":
                tado_window.setdefault(room, []).append((r.time, r.value_text == "true"))
            elif r.property == "heating" and r.value_num is not None:
                heating.setdefault(room, []).append((r.time, r.value_num))
            elif r.property == "target_temp" and r.value_num is not None:
                target.setdefault(room, []).append((r.time, r.value_num))

    ac_by_room: dict[str, list[tuple[datetime, str, str]]] = {}
    for f in ac_facts:
        ac_by_room.setdefault(f.room_name or "", []).append((f.time, f.fact_type, f.mode_name))

    return [
        RoomInputs(
            room_name=room,
            temps=list(by_device.values()),
            outdoor=outdoor,
            openings=openings.get(room, {}),
            heating=heating.get(room, []),
            target_temp=target.get(room, []),
            tado_window=tado_window.get(room, []),
            ac=ac_intervals(ac_by_room.get(room, []), end),
        )
        for room, by_device in sorted(temps.items())
        if room
    ]


async def run_thermal_assessment(conn: DBConnection) -> None:
    """Once per local day: an ml_thermal_room fact per room (see thermal.py).

    Runs on the first cycle at or after THERMAL_HOUR_UTC once the local night window has
    closed, before llm-analyst's 05:00 UTC room_thermal reads the facts. Idempotent per
    (day, room) through the facts' own `issued_for`, like the battery forecast.
    """
    tz = ZoneInfo(settings.thermal_tz)
    now = datetime.now(timezone.utc)
    issued_for = now.astimezone(tz).date()
    start, end = day_window(issued_for, tz)
    if now.hour < settings.thermal_hour_utc or now < end:
        return

    history = await fetch_thermal_history(conn, days=BASELINE_NIGHTS * 3)
    done = {h.get("room_name") for h in history if h.get("issued_for") == issued_for.isoformat()}

    _start = time.monotonic()
    readings = await fetch_thermal_readings(conn, start, end, settings.thermal_outdoor_device_id)
    ac_facts = await fetch_ac_facts(conn, start, end)
    rooms = build_thermal_inputs(
        readings,
        ac_facts,
        settings.thermal_outdoor_device_id,
        set(settings.thermal_exclude_device_ids),
        end,
    )

    assessments = suppress_house_wide([
        assess_room(inputs, issued_for, tz, [h for h in history if h.get("room_name") == inputs.room_name])
        for inputs in rooms
    ])

    written = 0
    for a in assessments:
        if a.room_name in done:
            continue
        await insert_fact(
            conn,
            fact_type="ml_thermal_room",
            description=describe_thermal(a),
            metadata=a.to_metadata(),
        )
        metrics.thermal_assessments_total.labels(status=a.status).inc()
        written += 1

    logger.info(
        "thermal_assessment_complete",
        issued_for=issued_for.isoformat(),
        rooms=len(rooms),
        written=written,
        duration_s=round(time.monotonic() - _start, 2),
    )
