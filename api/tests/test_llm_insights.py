"""Row -> schema mapping for /insights/llm.

The SQL join itself is exercised against Postgres directly (its lateral-join
and null-degradation behaviour cannot be reproduced by mocking); these cover the
Python side, where the shapes coming back from asyncpg vary.
"""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

from app.routers.llm_insights import _to_insight


def _row(**overrides):
    """A result row as returned by the enriched insights query."""
    base = dict(
        id=1,
        time=datetime(2026, 7, 28, 9, 0, tzinfo=timezone.utc),
        device_id=None,
        fact_type="llm_room_digest",
        description="Kitchen held 23C overnight.",
        metadata={"source": "room_digest", "room_name": "Bucatarie"},
        provider="local",
        model="phi-3.5-mini-Q2_K.gguf",
        run_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        shadow_provider="claude",
        shadow_model="claude-haiku-4-5",
        shadow_output="**Kitchen Summary:** stable overnight.",
        shadow_is_no_insight=False,
        shadow_latency_ms=2709,
        shadow_input_tokens=812,
        shadow_output_tokens=96,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_maps_provenance_and_shadow():
    insight = _to_insight(_row())

    assert insight.provider == "local"
    assert insight.model == "phi-3.5-mini-Q2_K.gguf"
    assert insight.run_id == "11111111-1111-1111-1111-111111111111"
    assert insight.metadata["room_name"] == "Bucatarie"

    assert insight.shadow.provider == "claude"
    assert insight.shadow.model == "claude-haiku-4-5"
    assert insight.shadow.latency_ms == 2709
    assert insight.shadow.is_no_insight is False


def test_shadow_is_none_when_claude_did_not_run():
    """Claude disabled, over budget, or its job dropped from a full queue."""
    insight = _to_insight(_row(
        shadow_provider=None, shadow_model=None, shadow_output=None,
        shadow_is_no_insight=None, shadow_latency_ms=None,
        shadow_input_tokens=None, shadow_output_tokens=None,
    ))

    assert insight.shadow is None
    # the insight itself still carries its own provenance
    assert insight.provider == "local"


def test_unresolved_run_leaves_provenance_null():
    """A fact whose A/B run could not be matched still renders, without a badge."""
    insight = _to_insight(_row(
        provider=None, model=None, run_id=None,
        shadow_provider=None, shadow_model=None, shadow_output=None,
        shadow_is_no_insight=None, shadow_latency_ms=None,
        shadow_input_tokens=None, shadow_output_tokens=None,
    ))

    assert insight.provider is None
    assert insight.run_id is None
    assert insight.shadow is None
    assert insight.description == "Kitchen held 23C overnight."


def test_metadata_decoded_when_driver_returns_json_text():
    """Guards against a driver/codec change handing back raw JSONB text."""
    insight = _to_insight(_row(metadata='{"source": "room_digest", "room_name": "Sufragerie"}'))

    assert insight.metadata["room_name"] == "Sufragerie"


def test_null_metadata_becomes_empty_dict():
    insight = _to_insight(_row(metadata=None))

    assert insight.metadata == {}


def test_no_insight_shadow_is_preserved():
    """Claude judging the data unremarkable is signal, not an empty panel."""
    insight = _to_insight(_row(shadow_output="NO_INSIGHT", shadow_is_no_insight=True))

    assert insight.shadow.is_no_insight is True
    assert insight.shadow.output == "NO_INSIGHT"
