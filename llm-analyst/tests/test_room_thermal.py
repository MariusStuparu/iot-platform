"""room_thermal narrates ml-analyst's ml_thermal_room facts; it no longer judges raw temperatures."""

import uuid

import src.analysis as analysis
from src.runner import GenOutcome


class _FakeConn:
    async def fetch(self, *a, **k):
        return []

    async def execute(self, *a, **k):
        return None


async def _coro(value):
    return value


QUIET = {
    "room_name": "Hol intrare", "status": "ok", "k_per_h": 0.0019, "k_baseline": 0.0018,
    "flags": [], "events": [], "house_wide": False,
}
FLAGGED = {
    "room_name": "Bucatarie", "status": "ok", "k_per_h": 0.0159, "tau_h": 62.9,
    "k_baseline": 0.003, "baseline_nights": 9, "clean_hours": 5.83, "mean_delta_t": 6.48,
    "drop_c": 0.6, "heating_hours": None, "degree_hours": None, "demand_index": None,
    "demand_baseline": None, "flags": ["cooling_faster"], "house_wide": False,
    "events": [{
        "type": "opening_while_heating", "device": "DOOR kitchen",
        "start": "2026-11-19T19:00+02:00", "minutes": 12.0, "temp_drop": 0.4, "mean_delta_t": 15.2,
    }],
}


def _wire(monkeypatch, assessments):
    calls = []
    written = []

    async def fake_run_generation(conn, *, analysis_type, system, user, max_tokens, room_name=None):
        calls.append({"analysis_type": analysis_type, "system": system, "user": user, "room": room_name})
        return GenOutcome(text="The kitchen lost heat faster than usual.", run_id=uuid.uuid4())

    async def fake_insert_fact(conn, *, fact_type, description, metadata, device_id=None):
        written.append({"fact_type": fact_type, "metadata": metadata})

    monkeypatch.setattr(analysis, "run_generation", fake_run_generation)
    monkeypatch.setattr(analysis, "insert_fact", fake_insert_fact)
    monkeypatch.setattr(
        analysis, "fetch_thermal_assessments",
        lambda *a, **k: _coro([(m, f"{m['room_name']}: summary") for m in assessments]),
    )
    monkeypatch.setattr(analysis, "load_room_knowledge", lambda room: "")
    return calls, written


async def test_quiet_rooms_never_reach_the_model(monkeypatch):
    calls, written = _wire(monkeypatch, [QUIET])
    await analysis.run_room_thermal(_FakeConn())
    assert calls == [] and written == []


async def test_no_assessment_yet_does_nothing(monkeypatch):
    calls, written = _wire(monkeypatch, [])
    await analysis.run_room_thermal(_FakeConn())
    assert calls == [] and written == []


async def test_flagged_room_prompt_carries_the_computed_findings(monkeypatch):
    calls, written = _wire(monkeypatch, [QUIET, FLAGGED])
    await analysis.run_room_thermal(_FakeConn())

    assert [c["room"] for c in calls] == ["Bucatarie"]
    user = calls[0]["user"]
    assert "cooling_faster" in user
    assert "0.0159" in user and "0.003" in user
    assert "DOOR kitchen" in user and "12 min" in user and "19:00" in user
    # The 24h min/max table the old prompt judged from is gone.
    assert "Indoor Temperatures" not in user

    assert written[0]["fact_type"] == "llm_room_thermal"
    assert written[0]["metadata"]["room_name"] == "Bucatarie"
    assert written[0]["metadata"]["flags"] == ["cooling_faster"]


async def test_system_prompt_forbids_the_old_backwards_reasoning():
    prompt = analysis.THERMAL_SYSTEM_PROMPT.lower()
    assert "do not compute" in prompt
    assert "insulat" in prompt  # explicitly rules out insulation judgements from indoor vs outdoor
