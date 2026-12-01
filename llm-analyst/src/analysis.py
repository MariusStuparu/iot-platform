from __future__ import annotations

import json
import statistics
from typing import TYPE_CHECKING

import structlog

from . import metrics
from .config import settings
from .db import (
    fetch_battery_status,
    fetch_exterior_readings,
    fetch_light_summary,
    fetch_motion_summary,
    fetch_recent_facts,
    fetch_room_temperatures,
    fetch_thermal_assessments,
    insert_fact,
)
from .knowledge import load_room_knowledge, semi_outdoor_rooms
from .llm import (
    ANOMALY_SYSTEM_PROMPT,
    BATTERY_SYSTEM_PROMPT,
    DIGEST_SYSTEM_PROMPT,
    THERMAL_SYSTEM_PROMPT,
)
from .runner import run_generation
from .verdict import is_no_insight

if TYPE_CHECKING:
    from .db import DBConnection

logger = structlog.get_logger()

# Rule-engine facts that restate a reading every hour rather than flag anything. They are
# ~90% of fact volume, so left in they crowd real alerts out of the anomaly prompt's 30-fact
# window and hand the model a list of per-room temperatures to compare.
ROUTINE_FACT_TYPES = (
    "avg_temperature",
    "exterior_temperature",
    "exterior_pressure",
    "exterior_humidity",
    "exterior_luminosity",
    "ml_forecast_energy",
)

# Indoor rooms within this many °C of the indoor median are normal (sun, cooking, appliances).
# Mirrors the rule in ANOMALY_SYSTEM_PROMPT — but enforced here, because Qwen3-4B ignores the
# prompt rule whenever the rooms are listed side by side (2026-10-03/04 kitchen insights).
INDOOR_NORMAL_SPREAD_C = 2.0


def _num(value, spec: str) -> str:
    """Format a number, or 'n/a' when a SQL aggregate (AVG/MIN/MAX) came back NULL."""
    return format(value, spec) if value is not None else "n/a"


SEMI_OUTDOOR_HEADING = "## Semi-outdoor Spaces (open to outside air — they track outdoor temperature)"


def _format_temperatures(rooms, exterior, semi_outdoor: bool = False) -> str:
    """24h temperatures for one room's digest; a semi-outdoor room is not labelled indoor."""
    lines = [
        f"{SEMI_OUTDOOR_HEADING}, last 24h" if semi_outdoor else "## Indoor Temperatures (last 24h)"
    ]
    for r in rooms:
        lines.append(
            f"- {r.room_name} ({r.device_name}): avg {_num(r.avg_value, '.1f')}°C, "
            f"min {_num(r.min_value, '.1f')}°C, max {_num(r.max_value, '.1f')}°C"
        )
    lines.append("\n## Exterior / Weather")
    for e in exterior:
        lines.append(
            f"- {e.device_name} ({e.device_type}): avg {_num(e.avg_value, '.1f')}, "
            f"min {_num(e.min_value, '.1f')}, max {_num(e.max_value, '.1f')}"
        )
    return "\n".join(lines)


def _format_anomaly_temperatures(
    rooms, exterior, semi_outdoor: frozenset[str] = frozenset()
) -> str:
    """Like `_format_temperatures`, but rooms within the normal spread collapse into one line.

    Only a room deviating from the indoor median by INDOOR_NORMAL_SPREAD_C or more is listed
    by name, so an ordinary 1°C kitchen-vs-bedroom gap is never presented as a comparison.
    Rooms named in `semi_outdoor` (balcony, terrace) stay out of the indoor median and are
    listed beside the weather instead — otherwise a balcony with a vent window open is a
    permanent "−4°C from the indoor median" outlier (2026-11-03..05 insights).
    """
    measured = [
        r for r in rooms if r.avg_value is not None and r.room_name not in semi_outdoor
    ]
    outside = [r for r in rooms if r.avg_value is not None and r.room_name in semi_outdoor]
    lines = ["## Indoor Temperatures (last 2h)"]
    if measured:
        median = statistics.median(r.avg_value for r in measured)
        normal = [r for r in measured if abs(r.avg_value - median) < INDOOR_NORMAL_SPREAD_C]
        outliers = [r for r in measured if abs(r.avg_value - median) >= INDOOR_NORMAL_SPREAD_C]
        if normal:
            lo = min(r.avg_value for r in normal)
            hi = max(r.avg_value for r in normal)
            lines.append(
                f"- {len(normal)} rooms between {lo:.1f}°C and {hi:.1f}°C — "
                "normal indoor spread, not an anomaly"
            )
        for r in outliers:
            lines.append(
                f"- {r.room_name} ({r.device_name}): avg {r.avg_value:.1f}°C, "
                f"{r.avg_value - median:+.1f}°C from the indoor median"
            )
    if outside:
        lines.append(f"\n{SEMI_OUTDOOR_HEADING}")
        for r in outside:
            lines.append(
                f"- {r.room_name} ({r.device_name}): avg {r.avg_value:.1f}°C, "
                f"min {_num(r.min_value, '.1f')}°C, max {_num(r.max_value, '.1f')}°C — "
                "colder than indoor rooms is expected, not an anomaly"
            )
    lines.append("\n## Exterior / Weather")
    for e in exterior:
        lines.append(
            f"- {e.device_name} ({e.device_type}): avg {_num(e.avg_value, '.1f')}, "
            f"min {_num(e.min_value, '.1f')}, max {_num(e.max_value, '.1f')}"
        )
    return "\n".join(lines)


def _format_batteries(batteries) -> str:
    if not batteries:
        return "No battery drain data available."
    lines = ["Battery readings:"]
    for b in batteries:
        remaining = ""
        if b.days_remaining is not None and b.replace_by is not None:
            # The date comes from ml-analyst's forecast, never left to the LLM: a 4B local
            # model has no reliable sense of "today" and anchors date arithmetic to a stale
            # internal prior, producing plausible-looking but wrong (sometimes past) dates.
            remaining = (
                f", ~{b.days_remaining:.0f} days remaining "
                f"(replace by {b.replace_by.isoformat()})"
            )
        lines.append(
            f"- {b.device_name} ({b.room_name}): {_num(b.avg_level, '.0f')}%, "
            f"drain {_num(b.daily_drain, '.2f')}%/day{remaining}"
        )
    return "\n".join(lines)


def _format_motion(motion) -> str:
    if not motion:
        return "No motion data."
    lines = ["## Motion Activity (last 24h)"]
    for m in motion:
        lines.append(f"- {m.room_name} ({m.device_name}): {m.total_events} events")
    return "\n".join(lines)


def _format_lights(lights) -> str:
    if not lights:
        return "No light data."
    lines = ["## Lights (last 24h)"]
    for l in lights:
        brightness = f", avg brightness {l.avg_brightness:.0f}%" if l.avg_brightness else ""
        lines.append(
            f"- {l.room_name} ({l.device_name}): {l.total_on} on / {l.total_off} off{brightness}"
        )
    return "\n".join(lines)


def _format_facts(facts) -> str:
    if not facts:
        return "No recent facts."
    lines = ["## Recent Facts/Alerts"]
    for f in facts[:20]:
        lines.append(f"- [{f.fact_type}] {f.description}")
    return "\n".join(lines)


async def run_room_digests(conn: DBConnection) -> None:
    logger.info("room_digests_starting")

    rooms_temp = await fetch_room_temperatures(conn, hours=24)
    if not rooms_temp:
        logger.info("room_digests_skipped", reason="no_temperature_data")
        return

    exterior = await fetch_exterior_readings(conn, hours=24)

    batteries = await fetch_battery_status(conn)
    motion = await fetch_motion_summary(conn, hours=24)
    lights = await fetch_light_summary(conn, hours=24)

    room_names = sorted({r.room_name for r in rooms_temp})

    for room_name in room_names:
        room_temps = [r for r in rooms_temp if r.room_name == room_name]
        room_batteries = [b for b in batteries if b.room_name == room_name]
        room_motion = [m for m in motion if m.room_name == room_name]
        room_lights = [l for l in lights if l.room_name == room_name]
        room_facts = await fetch_recent_facts(conn, hours=24, room_name=room_name)

        user_prompt = "\n\n".join([
            _format_temperatures(
                room_temps, exterior, semi_outdoor=room_name in semi_outdoor_rooms()
            ),
            _format_batteries(room_batteries),
            _format_motion(room_motion),
            _format_lights(room_lights),
            _format_facts(room_facts),
        ])

        # Per-room knowledge only — the full base overflows the local context window.
        knowledge = load_room_knowledge(room_name)
        if knowledge:
            user_prompt = f"## Room Knowledge\n{knowledge}\n\n{user_prompt}"

        metrics.analysis_runs_total.labels(analysis_type="room_digest").inc()
        logger.info("room_digest_prompting", room=room_name, prompt_length=len(user_prompt))
        digest = await run_generation(
            conn,
            analysis_type="room_digest",
            system=DIGEST_SYSTEM_PROMPT,
            user=user_prompt,
            max_tokens=256,
            room_name=room_name,
        )

        await insert_fact(
            conn,
            fact_type="llm_room_digest",
            description=digest.text,
            metadata={
                "source": "room_digest",
                "room_name": room_name,
                "run_id": str(digest.run_id),
            },
        )
        metrics.insights_written_total.labels(fact_type="llm_room_digest").inc()
        logger.info("room_digest_complete", room=room_name, digest_length=len(digest.text))


async def run_anomaly_check(conn: DBConnection) -> None:
    logger.info("anomaly_check_starting")

    facts = await fetch_recent_facts(conn, hours=2, limit=30, exclude_types=ROUTINE_FACT_TYPES)
    if not facts:
        logger.info("anomaly_check_skipped", reason="no_recent_facts")
        return

    rooms = await fetch_room_temperatures(conn, hours=2)
    exterior = await fetch_exterior_readings(conn, hours=2)

    user_prompt = "\n\n".join([
        _format_facts(facts),
        _format_anomaly_temperatures(rooms, exterior, semi_outdoor_rooms()),
    ])

    metrics.analysis_runs_total.labels(analysis_type="anomaly_check").inc()
    logger.info("anomaly_check_prompting", fact_count=len(facts))
    insight = await run_generation(
        conn,
        analysis_type="anomaly_check",
        system=ANOMALY_SYSTEM_PROMPT,
        user=user_prompt,
        max_tokens=settings.model_max_tokens,
    )

    if is_no_insight(insight.text):
        metrics.no_insight_responses_total.labels(analysis_type="anomaly_check").inc()
        logger.info("anomaly_check_no_insight")
        return

    await insert_fact(
        conn,
        fact_type="llm_anomaly_insight",
        description=insight.text,
        metadata={
            "source": "anomaly_check",
            "fact_count": len(facts),
            "run_id": str(insight.run_id),
        },
    )
    metrics.insights_written_total.labels(fact_type="llm_anomaly_insight").inc()
    logger.info("anomaly_insight_created", insight_length=len(insight.text))


async def run_battery_analysis(conn: DBConnection) -> None:
    logger.info("battery_analysis_starting")

    batteries = await fetch_battery_status(conn)
    if not batteries:
        logger.info("battery_analysis_skipped", reason="no_battery_data")
        return

    user_prompt = _format_batteries(batteries)

    metrics.analysis_runs_total.labels(analysis_type="battery").inc()
    logger.info("battery_analysis_prompting", device_count=len(batteries))
    insight = await run_generation(
        conn,
        analysis_type="battery",
        system=BATTERY_SYSTEM_PROMPT,
        user=user_prompt,
        max_tokens=settings.model_max_tokens,
    )

    if is_no_insight(insight.text):
        metrics.no_insight_responses_total.labels(analysis_type="battery").inc()
        logger.info("battery_analysis_no_insight")
        return

    low_count = sum(
        1 for b in batteries
        if b.days_remaining is not None and b.days_remaining < 30
    )
    await insert_fact(
        conn,
        fact_type="llm_battery_insight",
        description=insight.text,
        metadata={
            "source": "battery_analysis",
            "device_count": len(batteries),
            "low_count": low_count,
            "run_id": str(insight.run_id),
        },
    )
    metrics.insights_written_total.labels(fact_type="llm_battery_insight").inc()
    logger.info("battery_analysis_complete", insight_length=len(insight.text), low_count=low_count)


_FLAG_TEXT = {
    "cooling_faster": "lost heat faster overnight than this room usually does",
    "heating_demand_up": "radiator worked harder than usual for the outdoor temperature",
}
_EVENT_TEXT = {
    "opening_while_heating": "opened while heating",
    "long_opening": "open a long time while cold outside",
    "tado_window_open": "radiator valve detected an open window",
    "ac_heating_conflict": "A/C cooling while the radiator heated",
}


def _format_thermal(meta: dict, description: str) -> str:
    """The computed findings for one room, already interpreted — nothing left to judge."""

    def n(key: str, spec: str) -> str:
        return _num(meta.get(key), spec)

    lines = [f"## Thermal assessment: {meta['room_name']}", f"Summary: {description}"]
    flags = meta.get("flags") or []
    if flags:
        lines.append("\nFlags:")
    for flag in flags:
        if flag == "cooling_faster":
            lines.append(
                f"- cooling_faster ({_FLAG_TEXT[flag]}): {n('k_per_h', '.4f')}/h vs usual "
                f"{n('k_baseline', '.4f')}/h; fell {n('drop_c', '.1f')}°C over "
                f"{n('clean_hours', '.1f')} undisturbed hours, {n('mean_delta_t', '.1f')}°C above outdoors"
            )
        elif flag == "heating_demand_up":
            ratio = (
                meta["demand_index"] / meta["demand_baseline"]
                if meta.get("demand_index") and meta.get("demand_baseline")
                else None
            )
            lines.append(
                f"- heating_demand_up ({_FLAG_TEXT[flag]}): heating ran {n('heating_hours', '.1f')} h "
                f"for {n('degree_hours', '.0f')} degree-hours, {_num(ratio, '.1f')}× usual"
            )
        else:
            lines.append(f"- {flag}")
    events = meta.get("events") or []
    if events:
        lines.append("\nEvents (last 24h):")
    for e in events:
        when = e["start"][11:16]
        detail = [f"{_num(e.get('minutes'), '.0f')} min"]
        if e.get("temp_drop") is not None:
            detail.append(f"room fell {e['temp_drop']:.1f}°C")
        if e.get("mean_delta_t") is not None:
            detail.append(f"{e['mean_delta_t']:.0f}°C warmer than outdoors")
        lines.append(
            f"- {when} {e['device']}: {e['type']} ({_EVENT_TEXT.get(e['type'], e['type'])}), "
            + ", ".join(detail)
        )
    return "\n".join(lines)


async def run_room_thermal(conn: DBConnection) -> None:
    """Narrate ml-analyst's per-room thermal findings; rooms with nothing flagged cost no LLM call.

    The old version asked the model to judge insulation from a 24h avg/min/max table. It
    said NO_INSIGHT 396 times in 401 and reasoned backwards on the other 5, because the
    question could not be answered from that input (see ml-analyst/src/thermal.py).
    """
    logger.info("room_thermal_starting")

    assessments = await fetch_thermal_assessments(conn, hours=24)
    if not assessments:
        logger.info("room_thermal_skipped", reason="no_thermal_assessment")
        return

    for meta, description in assessments:
        room_name = meta["room_name"]
        if not (meta.get("flags") or meta.get("events")):
            metrics.thermal_rooms_skipped_total.inc()
            logger.info("room_thermal_nothing_flagged", room=room_name)
            continue

        user_prompt = _format_thermal(meta, description)
        knowledge = load_room_knowledge(room_name)
        if knowledge:
            user_prompt = f"## Room Knowledge\n{knowledge}\n\n{user_prompt}"

        metrics.analysis_runs_total.labels(analysis_type="room_thermal").inc()
        logger.info("room_thermal_prompting", room=room_name)
        analysis = await run_generation(
            conn,
            analysis_type="room_thermal",
            system=THERMAL_SYSTEM_PROMPT,
            user=user_prompt,
            max_tokens=256,
            room_name=room_name,
        )

        if is_no_insight(analysis.text):
            metrics.no_insight_responses_total.labels(analysis_type="room_thermal").inc()
            logger.info("room_thermal_no_insight", room=room_name)
            continue

        await insert_fact(
            conn,
            fact_type="llm_room_thermal",
            description=analysis.text,
            metadata={
                "source": "room_thermal",
                "room_name": room_name,
                "run_id": str(analysis.run_id),
                "issued_for": meta.get("issued_for"),
                "flags": meta.get("flags") or [],
                "event_types": sorted({e["type"] for e in meta.get("events") or []}),
            },
        )
        metrics.insights_written_total.labels(fact_type="llm_room_thermal").inc()
        logger.info("room_thermal_complete", room=room_name, analysis_length=len(analysis.text))
