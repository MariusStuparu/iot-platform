from datetime import datetime

from pydantic import BaseModel

from .fact import FactResponse


class LlmSummaryResponse(BaseModel):
    """Flat HC3-friendly response — no nested objects, no arrays.

    Fields for the two global insight types are declared explicitly.
    Per-room fields (digest_*, thermal_*, and their *_age_minutes counterparts)
    are added dynamically using sanitized room name keys, e.g. digest_living_room_text.
    HC3 Lua accesses all fields as data.fieldname directly.

    *_age_minutes fields let HC3 QuickApps display freshness and drive
    staleness-based automations without parsing ISO-8601 timestamps in Lua.
    """

    status: str = "ok"

    anomaly_time: datetime | None = None
    anomaly_text: str | None = None
    anomaly_age_minutes: int | None = None

    battery_time: datetime | None = None
    battery_text: str | None = None
    battery_device_count: int | None = None
    battery_low_count: int | None = None
    battery_age_minutes: int | None = None

    model_config = {"extra": "allow"}


class LlmTypesResponse(BaseModel):
    status: str = "ok"
    types: list[str]


class ShadowRun(BaseModel):
    """The Claude shadow generation paired with a stored insight.

    llm-analyst runs the local provider as canonical and Claude as a shadow on the
    same prompt; only the local output becomes a fact. This is the discarded half,
    recovered from llm_ab_runs so the two can be read side by side.
    """

    provider: str
    model: str
    output: str
    is_no_insight: bool
    latency_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


class LlmInsightResponse(FactResponse):
    """A fact plus its generation provenance. Fields are additive over FactResponse.

    provider/model/run_id are null for facts whose A/B run could not be resolved
    (e.g. rows aged out of llm_ab_runs). shadow is null whenever Claude was
    disabled, over budget, or its job was dropped from a full queue.
    """

    provider: str | None = None
    model: str | None = None
    run_id: str | None = None
    shadow: ShadowRun | None = None