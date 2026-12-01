import json
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..schemas.llm_insights import (
    LlmInsightResponse,
    LlmSummaryResponse,
    LlmTypesResponse,
    ShadowRun,
)

router = APIRouter(prefix="/insights/llm", tags=["llm-insights"])


def _since_yesterday() -> datetime:
    """Return yesterday's midnight UTC — the start of the rolling today+yesterday window."""
    now = datetime.now(timezone.utc)
    return (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def _room_key(room_name: str) -> str:
    """Sanitize a room name to a flat field key segment.

    'Living Room' -> 'living_room'
    """
    return re.sub(r"[^a-z0-9]+", "_", room_name.lower()).strip("_")


@router.get("/types", response_model=LlmTypesResponse)
async def llm_fact_types(db: AsyncSession = Depends(get_db)):
    """Distinct llm_* fact types present in the database (all time)."""
    result = await db.execute(
        text("SELECT DISTINCT fact_type FROM facts WHERE fact_type LIKE 'llm_%' ORDER BY fact_type")
    )
    return LlmTypesResponse(types=[row[0] for row in result.fetchall()])


@router.get("/summary", response_model=LlmSummaryResponse)
async def llm_summary(db: AsyncSession = Depends(get_db)):
    """Latest llm_* fact per type (and per room for per-room types) from today and yesterday.

    Returns a flat JSON object suitable for Fibaro HC3 QuickApp consumption.
    All fields are scalar — no nested objects, no arrays.
    HTTP 503 when no llm_* facts exist in the window (HC3 treats this as 'not ready yet').
    """
    since = _since_yesterday()
    result = await db.execute(
        text("""
            SELECT DISTINCT ON (fact_type, (metadata->>'room_name'))
                time,
                fact_type,
                description,
                metadata->>'room_name'      AS room_name,
                (metadata->>'fact_count')::int   AS fact_count,
                (metadata->>'device_count')::int AS device_count,
                (metadata->>'low_count')::int    AS low_count
            FROM facts
            WHERE fact_type LIKE 'llm_%'
              AND time >= :since
            ORDER BY fact_type, (metadata->>'room_name'), time DESC
        """),
        {"since": since},
    )
    rows = result.fetchall()

    if not rows:
        raise HTTPException(status_code=503, detail="No llm insights available for today or yesterday")

    now = datetime.now(timezone.utc)

    def _age_minutes(ts: datetime) -> int:
        return max(0, int((now - ts).total_seconds() // 60))

    summary: dict = {
        "status": "ok",
        "anomaly_time": None,
        "anomaly_text": None,
        "anomaly_age_minutes": None,
        "battery_time": None,
        "battery_text": None,
        "battery_device_count": None,
        "battery_low_count": None,
        "battery_age_minutes": None,
    }

    for row in rows:
        ft = row.fact_type
        if ft == "llm_anomaly_insight":
            summary["anomaly_time"] = row.time
            summary["anomaly_text"] = row.description
            summary["anomaly_age_minutes"] = _age_minutes(row.time)
        elif ft == "llm_battery_insight":
            summary["battery_time"] = row.time
            summary["battery_text"] = row.description
            summary["battery_device_count"] = row.device_count
            summary["battery_low_count"] = row.low_count
            summary["battery_age_minutes"] = _age_minutes(row.time)
        elif ft == "llm_room_digest" and row.room_name:
            key = _room_key(row.room_name)
            summary[f"digest_{key}_time"] = row.time
            summary[f"digest_{key}_text"] = row.description
            summary[f"digest_{key}_age_minutes"] = _age_minutes(row.time)
        elif ft == "llm_room_thermal" and row.room_name:
            key = _room_key(row.room_name)
            summary[f"thermal_{key}_time"] = row.time
            summary[f"thermal_{key}_text"] = row.description
            summary[f"thermal_{key}_age_minutes"] = _age_minutes(row.time)

    return LlmSummaryResponse(**summary)


# Resolves the A/B run behind each insight. The lateral joins matter: the legacy
# text fallback can match several rows, and a plain LEFT JOIN would multiply the
# result set — one fact silently becoming several. LIMIT 1 inside the lateral
# collapses that at the join, so one fact can only ever yield one row.
#
# run_id is compared as text rather than cast to uuid so a malformed metadata
# value returns no match instead of raising and 500-ing the whole endpoint.
_INSIGHTS_SQL = """
    SELECT
        f.id, f.time, f.device_id, f.fact_type, f.description, f.metadata,
        local_run.provider AS provider,
        local_run.model    AS model,
        local_run.run_id   AS run_id,
        shadow.provider      AS shadow_provider,
        shadow.model         AS shadow_model,
        shadow.output        AS shadow_output,
        shadow.is_no_insight AS shadow_is_no_insight,
        shadow.latency_ms    AS shadow_latency_ms,
        shadow.input_tokens  AS shadow_input_tokens,
        shadow.output_tokens AS shadow_output_tokens
    FROM facts f
    LEFT JOIN LATERAL (
        SELECT r.run_id, r.provider, r.model
        FROM llm_ab_runs r
        WHERE r.provider = 'local'
          AND (
            r.run_id::text = f.metadata->>'run_id'
            OR (f.metadata->>'run_id' IS NULL AND r.output = f.description)
          )
        ORDER BY r.ts DESC
        LIMIT 1
    ) local_run ON TRUE
    LEFT JOIN LATERAL (
        SELECT r.provider, r.model, r.output, r.is_no_insight,
               r.latency_ms, r.input_tokens, r.output_tokens
        FROM llm_ab_runs r
        WHERE r.provider = 'claude'
          AND r.run_id = local_run.run_id
        ORDER BY r.ts DESC
        LIMIT 1
    ) shadow ON TRUE
    WHERE f.fact_type LIKE 'llm_%'
      {filters}
    ORDER BY f.time DESC
    LIMIT :limit
"""


def _to_insight(row) -> LlmInsightResponse:
    metadata = row.metadata
    if isinstance(metadata, str):
        metadata = json.loads(metadata)

    shadow = None
    if row.shadow_output is not None:
        shadow = ShadowRun(
            provider=row.shadow_provider,
            model=row.shadow_model,
            output=row.shadow_output,
            is_no_insight=row.shadow_is_no_insight,
            latency_ms=row.shadow_latency_ms,
            input_tokens=row.shadow_input_tokens,
            output_tokens=row.shadow_output_tokens,
        )

    return LlmInsightResponse(
        id=row.id,
        time=row.time,
        device_id=row.device_id,
        fact_type=row.fact_type,
        description=row.description,
        metadata=metadata or {},
        provider=row.provider,
        model=row.model,
        run_id=str(row.run_id) if row.run_id else None,
        shadow=shadow,
    )


@router.get("", response_model=list[LlmInsightResponse])
async def list_llm_insights(
    fact_type: str | None = Query(None),
    room_name: str | None = Query(None),
    from_time: datetime | None = Query(None, alias="from"),
    to_time: datetime | None = Query(None, alias="to"),
    limit: int = Query(50, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """List llm_* facts with generation provenance, defaulting to today and yesterday.

    Each insight carries the provider and model that authored it, plus the Claude
    shadow run for the same prompt when one exists.

    Explicit 'from'/'to' params override the default window for historical queries.
    The 'fact_type' param must start with 'llm_' if provided.
    The 'room_name' param filters on the room_name field inside the fact metadata.
    """
    if fact_type is not None and not fact_type.startswith("llm_"):
        raise HTTPException(status_code=422, detail="fact_type must start with 'llm_'")

    # Apply default today+yesterday window when no explicit time range is given
    if from_time is None and to_time is None:
        from_time = _since_yesterday()

    filters = []
    params: dict = {"limit": limit}

    if fact_type is not None:
        filters.append("AND f.fact_type = :fact_type")
        params["fact_type"] = fact_type
    if room_name is not None:
        filters.append("AND f.metadata->>'room_name' = :room_name")
        params["room_name"] = room_name
    if from_time is not None:
        filters.append("AND f.time >= :from_time")
        params["from_time"] = from_time
    if to_time is not None:
        filters.append("AND f.time <= :to_time")
        params["to_time"] = to_time

    sql = _INSIGHTS_SQL.format(filters="\n      ".join(filters))
    result = await db.execute(text(sql), params)
    return [_to_insight(row) for row in result.fetchall()]