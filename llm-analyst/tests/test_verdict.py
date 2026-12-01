import pytest

from src.verdict import is_no_insight


@pytest.mark.parametrize("text", [
    "NO_INSIGHT",
    "NO_INSIGHT.",
    "  no_insight!",
    # 2026-10-05 anomaly fact: prose reasoning, verdict last.
    "The balcony is significantly cooler than indoor rooms ... No actionable insight beyond "
    "the temperature gradient. NO_INSIGHT",
    # 2026-07-26 battery fact: verdict per device.
    "WEATHER WS90 NO_INSIGHT\nFLOOD kitchen NO_INSIGHT",
    "MOTION kitchen: replace by 2026-07-20, estimated replacement in ~18 days\n\nNO_INSIGHT",
    "**NO_INSIGHT**",
    "",  # nothing to say is not a fact either
    "   \n",
])
def test_verdict_anywhere_means_no_insight(text):
    assert is_no_insight(text)


@pytest.mark.parametrize("text", [
    "Kitchen ran warm overnight.",
    "MOTION kitchen (Bucatarie): replace by 2026-10-27.",
    "There is no insight to add about X but door left open",  # prose, not the token
    "NO_INSIGHTS_TABLE",  # a different identifier
])
def test_real_insights_pass(text):
    assert not is_no_insight(text)
