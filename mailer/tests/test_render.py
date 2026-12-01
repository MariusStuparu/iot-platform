from datetime import date, datetime, timezone

from src.message import referenced_cids
from src.queries import (
    AnomalyInsight,
    ApplianceEnergy,
    BatteryInsight,
    BatteryStatus,
    EventCount,
    MlAnomaly,
    MonthTotal,
    RoomNarrative,
)
from src.render import render_daily, render_monthly
from src.reports import DailyReport, MonthlyReport

START = datetime(2026, 9, 23, 7, 0, tzinfo=timezone.utc)
END = datetime(2026, 9, 24, 7, 0, tzinfo=timezone.utc)


def _daily(**overrides) -> DailyReport:
    base = dict(
        day=date(2026, 9, 24),
        start=START,
        end=END,
        anomaly_insights=[],
        ml_anomalies=[],
        battery_insight=None,
        batteries=[],
        rooms=[],
        events=[],
    )
    base.update(overrides)
    return DailyReport(**base)


def _monthly(**overrides) -> MonthlyReport:
    base = dict(month_start=date(2026, 8, 1), appliances=[], trend=[])
    base.update(overrides)
    return MonthlyReport(**base)


def _appliance(**overrides) -> ApplianceEnergy:
    base = dict(
        device_id=181,
        device_name="PLUG fridge",
        room_name="Bucatarie",
        kwh_cur=30.0,
        kwh_prev=25.0,
        hours_reported=700,
        hours_carried=44,
        hours_unknown=0,
        hours_known_prev=744,
        hours_unknown_prev=0,
    )
    base.update(overrides)
    return ApplianceEnergy(**base)


# --------------------------------------------------------------------- daily


def test_empty_daily_renders_every_section_without_raising():
    out = render_daily(_daily(), prefix="[Home]")
    for expected in (
        "No anomaly insights were recorded",
        "No battery insight was generated",
        "No room digests were recorded",
        "No events were recorded",
    ):
        assert expected in out.html
        assert expected in out.text


def test_daily_subject_carries_prefix_and_date():
    out = render_daily(_daily(), prefix="[Home]")
    assert out.subject == "[Home] Daily report — 2026-09-24"


def test_daily_states_the_actual_window_not_a_calendar_day():
    out = render_daily(_daily(), prefix="[Home]")
    assert "2026-09-23 07:00 to 2026-09-24 07:00 UTC" in out.text


def test_ml_anomalies_render_device_room_and_score():
    report = _daily(
        ml_anomalies=[
            MlAnomaly("ml_anomaly_temp", END, "d", 33, "TEMP living", "Sufragerie", -0.042)
        ]
    )
    out = render_daily(report, prefix="[Home]")
    assert "TEMP living" in out.html
    assert "Sufragerie" in out.html
    assert "-0.042" in out.html
    assert "lower score means more anomalous" in out.html


def test_repeated_ml_anomaly_shows_an_occurrence_count():
    report = _daily(
        ml_anomalies=[
            MlAnomaly(
                "ml_anomaly_battery", END, "d", 91, "MOTION kitchen", "Bucatarie", -0.133, 13
            )
        ]
    )
    out = render_daily(report, prefix="[Home]")
    assert "&times;13" in out.html
    assert "(x13)" in out.text


def test_single_occurrence_shows_no_count():
    report = _daily(
        ml_anomalies=[MlAnomaly("ml_anomaly_temp", END, "d", 33, "TEMP living", "Sufragerie", -0.01)]
    )
    out = render_daily(report, prefix="[Home]")
    assert "&times;" not in out.html
    assert "(x" not in out.text


def test_single_newlines_become_line_breaks_not_a_run_on():
    report = _daily(
        battery_insight=BatteryInsight(END, "replace by 2026-10-06\nMOTION kitchen: drain", 1, 1)
    )
    out = render_daily(report, prefix="[Home]")
    assert "replace by 2026-10-06<br>MOTION kitchen: drain" in out.html


def test_blank_line_separated_blocks_become_paragraphs():
    report = _daily(battery_insight=BatteryInsight(END, "first block\n\nsecond block", 1, 1))
    out = render_daily(report, prefix="[Home]")
    assert out.html.count("<p style=\"margin:0 0 8px") >= 2


def test_battery_table_shows_the_forecast_date():
    from datetime import date

    report = _daily(batteries=[BatteryStatus(47, "MOTION kitchen", "Bucatarie", 35.0, 1.06, 23.0, date(2026, 10, 27))])
    out = render_daily(report, prefix="[Home]")
    assert "2026-10-27" in out.html and "replace by 2026-10-27" in out.text


def test_battery_table_renders_na_for_missing_level():
    report = _daily(batteries=[BatteryStatus(91, "SENSOR hall", "Hol intrare", None, 1.0)])
    out = render_daily(report, prefix="[Home]")
    assert "n/a" in out.html


def test_room_sections_appear_in_both_html_and_text():
    report = _daily(
        rooms=[
            RoomNarrative("llm_room_digest", "Sufragerie", END, "Quiet day."),
            RoomNarrative("llm_room_thermal", "Sufragerie", END, "Stable at 22C."),
            RoomNarrative("llm_room_digest", "Bucatarie", END, "Fridge cycled often."),
        ]
    )
    out = render_daily(report, prefix="[Home]")
    for room in ("Sufragerie", "Bucatarie"):
        assert room in out.html
        assert room in out.text
    assert "Fridge cycled often." in out.text


def test_daily_anomaly_prose_is_included():
    report = _daily(anomaly_insights=[AnomalyInsight(END, "Nothing unusual overnight.", 4)])
    out = render_daily(report, prefix="[Home]")
    assert "Nothing unusual overnight." in out.html
    assert "Nothing unusual overnight." in out.text


def test_daily_events_strip_lists_counts():
    report = _daily(events=[EventCount("avg_temperature", 18)])
    out = render_daily(report, prefix="[Home]")
    assert "avg_temperature" in out.html
    assert "x18" in out.text


def test_battery_insight_prose_replaces_the_empty_sentence():
    report = _daily(battery_insight=BatteryInsight(END, "Two sensors need replacing.", 9, 2))
    out = render_daily(report, prefix="[Home]")
    assert "Two sensors need replacing." in out.html
    assert "No battery insight was generated" not in out.html


# ------------------------------------------------------------------- monthly


def test_empty_monthly_says_so():
    out = render_monthly(_monthly(), prefix="[Home]")
    assert "No metered appliance data was recorded" in out.html
    assert out.images == {}


def test_monthly_subject_uses_month_name():
    out = render_monthly(_monthly(), prefix="[Home]")
    assert out.subject == "[Home] Energy report — August 2026"


def test_new_appliance_renders_new_not_a_division_by_zero():
    report = _monthly(appliances=[_appliance(kwh_prev=0.0)])
    out = render_monthly(report, prefix="[Home]", chart_enabled=False)
    assert "new" in out.html


def test_delta_sign_is_correct_both_ways():
    up = render_monthly(
        _monthly(appliances=[_appliance(kwh_cur=30.0, kwh_prev=25.0)]),
        prefix="[Home]",
        chart_enabled=False,
    )
    assert "+20%" in up.html
    down = render_monthly(
        _monthly(appliances=[_appliance(kwh_cur=20.0, kwh_prev=25.0)]),
        prefix="[Home]",
        chart_enabled=False,
    )
    assert "-20%" in down.html


def test_partial_previous_month_suppresses_a_misleading_delta():
    """The month before the aggregate existed is only partly backfillable; an
    unguarded delta announces a ~200% jump that never happened."""
    report = _monthly(
        appliances=[_appliance(kwh_prev=8.0, hours_known_prev=190, hours_unknown_prev=554)]
    )
    out = render_monthly(report, prefix="[Home]", chart_enabled=False)
    assert "partial" in out.html
    assert "previous month only partly recorded" in out.html
    assert "%" not in out.text.split("Metered appliances:")[1].split("\n")[0]


def test_complete_previous_month_still_compares():
    out = render_monthly(_monthly(appliances=[_appliance()]), prefix="[Home]", chart_enabled=False)
    assert "+20%" in out.html


def test_unmeasured_hours_are_reported_not_extrapolated():
    """An offline plug must under-count visibly, never be scaled up to look complete."""
    report = _monthly(appliances=[_appliance(hours_reported=300, hours_carried=200, hours_unknown=244)])
    out = render_monthly(report, prefix="[Home]", chart_enabled=False)
    assert "Under-counted" in out.text
    assert "244h" in out.text
    assert "projected" not in out.html


def test_fully_measured_month_has_no_gap_warning():
    report = _monthly(appliances=[_appliance()])
    out = render_monthly(report, prefix="[Home]", chart_enabled=False)
    assert "Under-counted" not in out.text


def test_carried_hours_alone_are_not_a_gap():
    """Carrying the last wattage into an idle hour is normal, not missing data."""
    a = _appliance(hours_reported=100, hours_carried=644, hours_unknown=0)
    assert a.has_gap is False
    out = render_monthly(_monthly(appliances=[a]), prefix="[Home]", chart_enabled=False)
    assert "Under-counted" not in out.text


def test_footnote_counts_the_actual_plugs_not_a_hardcoded_six():
    report = _monthly(appliances=[_appliance(), _appliance(device_id=185)])
    out = render_monthly(report, prefix="[Home]", chart_enabled=False)
    assert "2 metered smart plugs" in out.html
    single = render_monthly(_monthly(appliances=[_appliance()]), prefix="[Home]", chart_enabled=False)
    assert "1 metered smart plug " in single.html


def test_monthly_says_metered_not_total():
    """Six plugs are not the house — the wording must not read as a utility bill."""
    out = render_monthly(_monthly(appliances=[_appliance()]), prefix="[Home]", chart_enabled=False)
    assert "Metered appliances" in out.html
    assert "not a whole-home total" in out.html


def test_chart_cids_all_resolve():
    report = _monthly(
        appliances=[_appliance()],
        trend=[MonthTotal(datetime(2026, 7, 1), 100.0), MonthTotal(datetime(2026, 8, 1), 120.0)],
    )
    out = render_monthly(report, prefix="[Home]", chart_enabled=True)
    assert out.images
    assert referenced_cids(out.html) == set(out.images)


def test_chart_disabled_emits_no_images():
    report = _monthly(appliances=[_appliance()])
    out = render_monthly(report, prefix="[Home]", chart_enabled=False)
    assert out.images == {}
    assert referenced_cids(out.html) == set()
