from __future__ import annotations

from dataclasses import dataclass
from html import escape

from .chart import render_bar_chart, render_column_chart
from .queries import CARRY_FORWARD_CAP_HOURS, ApplianceEnergy
from .reports import DailyReport, MonthlyReport, month_label

_CSS_BODY = (
    "margin:0;padding:24px;background:#f5f6f7;"
    "font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#212529;"
)
_CSS_CARD = "background:#ffffff;border-radius:8px;padding:20px 24px;margin-bottom:16px;"
_CSS_H2 = "margin:0 0 12px;font-size:16px;font-weight:600;color:#212529;"
_CSS_MUTED = "color:#868e96;font-size:13px;margin:0;"
_CSS_TABLE = "width:100%;border-collapse:collapse;font-size:13px;"
_CSS_TH = "text-align:left;padding:6px 8px;border-bottom:2px solid #e9ecef;color:#495057;"
_CSS_TD = "padding:6px 8px;border-bottom:1px solid #f1f3f5;"


@dataclass(frozen=True, slots=True)
class RenderedEmail:
    subject: str
    html: str
    text: str
    images: dict[str, bytes]  # cid -> PNG bytes


def _card(title: str, body: str) -> str:
    return f'<div style="{_CSS_CARD}"><h2 style="{_CSS_H2}">{escape(title)}</h2>{body}</div>'


def _empty(message: str) -> str:
    return f'<p style="{_CSS_MUTED}">{escape(message)}</p>'


def _paragraphs(text: str | None) -> str:
    """Blank-line-separated blocks become <p>; single newlines become <br>.

    The models emit both. Without the <br> a line-broken list collapses into a
    run-on sentence ("replace by 2026-10-06 MOTION kitchen: anomalous drain").
    """
    if not text:
        return ""
    blocks = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        lines = "<br>".join(escape(ln.strip()) for ln in block.strip().split("\n") if ln.strip())
        blocks.append(f'<p style="margin:0 0 8px;font-size:14px;line-height:1.5;">{lines}</p>')
    return "".join(blocks)


def _fmt(value: float | None, digits: int = 1, suffix: str = "") -> str:
    return "n/a" if value is None else f"{value:.{digits}f}{suffix}"


def _delta_label(item: ApplianceEnergy) -> str:
    """Month-over-month change, or why there isn't one.

    "partial" matters more than it looks: the month before this aggregate existed is
    only partly backfillable (raw readings are dropped at 30 days), so an unguarded
    delta would announce a ~200% jump in consumption that never happened.
    """
    if item.prev_incomplete:
        return "partial"
    if item.delta_pct is None:
        return "new"
    sign = "+" if item.delta_pct >= 0 else ""
    return f"{sign}{item.delta_pct:.0f}%"


# --------------------------------------------------------------------------- daily


def _section_anomalies(report: DailyReport) -> tuple[str, list[str]]:
    text: list[str] = ["ANOMALIES"]
    if not report.anomaly_insights and not report.ml_anomalies:
        text.append("No anomaly insights were recorded for this period.")
        return _card("Anomalies", _empty("No anomaly insights were recorded for this period.")), text

    html = ""
    if report.anomaly_insights:
        for insight in report.anomaly_insights:
            html += _paragraphs(insight.description)
            if insight.description:
                text.append(insight.description.strip())
    else:
        html += _empty("No anomaly narrative was generated for this period.")
        text.append("No anomaly narrative was generated for this period.")

    if report.ml_anomalies:
        rows = ""
        for a in report.ml_anomalies:
            where = a.room_name or "-"
            seen = f"&times;{a.occurrences}" if a.occurrences > 1 else ""
            rows += (
                f'<tr><td style="{_CSS_TD}">{escape(a.device_name or "-")}</td>'
                f'<td style="{_CSS_TD}">{escape(where)}</td>'
                f'<td style="{_CSS_TD}">{escape(a.fact_type.replace("ml_anomaly_", ""))}</td>'
                f'<td style="{_CSS_TD}">{_fmt(a.score, 3)}</td>'
                f'<td style="{_CSS_TD}">{seen}</td></tr>'
            )
            text.append(
                f"  - {a.device_name or '-'} ({where}) "
                f"{a.fact_type.replace('ml_anomaly_', '')} score={_fmt(a.score, 3)}"
                + (f" (x{a.occurrences})" if a.occurrences > 1 else "")
            )
        html += (
            f'<table style="{_CSS_TABLE}"><tr>'
            f'<th style="{_CSS_TH}">Device</th><th style="{_CSS_TH}">Room</th>'
            f'<th style="{_CSS_TH}">Kind</th><th style="{_CSS_TH}">Worst score</th>'
            f'<th style="{_CSS_TH}">Seen</th></tr>{rows}</table>'
            f'<p style="{_CSS_MUTED}">One row per device and kind; lower score means more anomalous.</p>'
        )
    else:
        html += _empty("No per-device anomalies were detected.")
        text.append("No per-device anomalies were detected.")

    return _card("Anomalies", html), text


def _section_batteries(report: DailyReport) -> tuple[str, list[str]]:
    text: list[str] = ["BATTERIES"]
    html = ""

    if report.battery_insight and report.battery_insight.description:
        html += _paragraphs(report.battery_insight.description)
        text.append(report.battery_insight.description.strip())
    else:
        html += _empty("No battery insight was generated for this period.")
        text.append("No battery insight was generated for this period.")

    if report.batteries:
        rows = ""
        for b in report.batteries:
            remaining = b.days_remaining
            replace_by = b.replace_by.isoformat() if b.replace_by else "n/a"
            rows += (
                f'<tr><td style="{_CSS_TD}">{escape(b.device_name or "-")}</td>'
                f'<td style="{_CSS_TD}">{escape(b.room_name or "-")}</td>'
                f'<td style="{_CSS_TD}">{_fmt(b.avg_level, 0, "%")}</td>'
                f'<td style="{_CSS_TD}">{_fmt(b.daily_drain, 2)}</td>'
                f'<td style="{_CSS_TD}">{"n/a" if remaining is None else f"{remaining:.0f}"}</td>'
                f'<td style="{_CSS_TD}">{replace_by}</td></tr>'
            )
            text.append(
                f"  - {b.device_name or '-'} ({b.room_name or '-'}) "
                f"{_fmt(b.avg_level, 0, '%')}, {_fmt(b.daily_drain, 2)}/day, "
                f"{'n/a' if remaining is None else f'{remaining:.0f} days left'}, "
                f"replace by {replace_by}"
            )
        html += (
            f'<table style="{_CSS_TABLE}"><tr>'
            f'<th style="{_CSS_TH}">Device</th><th style="{_CSS_TH}">Room</th>'
            f'<th style="{_CSS_TH}">Level</th><th style="{_CSS_TH}">Drain/day</th>'
            f'<th style="{_CSS_TH}">Days left</th><th style="{_CSS_TH}">Replace by</th></tr>'
            f'{rows}</table>'
        )
    else:
        html += _empty("No battery is draining measurably.")
        text.append("No battery is draining measurably.")

    return _card("Batteries", html), text


def _section_rooms(report: DailyReport) -> tuple[str, list[str]]:
    text: list[str] = ["ROOMS"]
    if not report.rooms:
        text.append("No room digests were recorded for this period.")
        return _card("Rooms", _empty("No room digests were recorded for this period.")), text

    by_room: dict[str, list[tuple[str, str | None]]] = {}
    for narrative in report.rooms:
        by_room.setdefault(narrative.room_name, []).append(
            (narrative.fact_type, narrative.description)
        )

    html = ""
    for room in sorted(by_room):
        html += f'<h3 style="margin:14px 0 6px;font-size:14px;">{escape(room)}</h3>'
        text.append(room)
        for _, description in sorted(by_room[room]):
            html += _paragraphs(description)
            if description:
                text.append(f"  {description.strip()}")
    return _card("Rooms", html), text


def _section_events(report: DailyReport) -> tuple[str, list[str]]:
    text: list[str] = ["EVENTS"]
    if not report.events:
        text.append("No events were recorded for this period.")
        return _card("Events", _empty("No events were recorded for this period.")), text

    parts = [f"{escape(e.fact_type)} &times;{e.n}" for e in report.events]
    text.extend(f"  - {e.fact_type} x{e.n}" for e in report.events)
    return _card("Events", f'<p style="{_CSS_MUTED}">{" &middot; ".join(parts)}</p>'), text


def render_daily(report: DailyReport, *, prefix: str, chart_enabled: bool = True) -> RenderedEmail:
    subject = f"{prefix} Daily report — {report.day.isoformat()}"
    window = (
        f"{report.start.strftime('%Y-%m-%d %H:%M')} to "
        f"{report.end.strftime('%Y-%m-%d %H:%M')} UTC"
    )

    cards = [_section_anomalies(report), _section_batteries(report), _section_rooms(report), _section_events(report)]
    body = "".join(card for card, _ in cards)
    text_lines = [subject, f"Window: {window}", ""]
    for _, lines in cards:
        text_lines.extend(lines)
        text_lines.append("")

    html = (
        f'<html><body style="{_CSS_BODY}">'
        f'<div style="max-width:680px;margin:0 auto;">'
        f'<p style="{_CSS_MUTED}">Window: {escape(window)}</p>'
        f"{body}"
        f'<p style="{_CSS_MUTED}">Generated by the mailer pod from facts already stored in TimescaleDB.</p>'
        f"</div></body></html>"
    )
    return RenderedEmail(subject=subject, html=html, text="\n".join(text_lines), images={})


# ------------------------------------------------------------------------- monthly


def render_monthly(
    report: MonthlyReport, *, prefix: str, chart_enabled: bool = True
) -> RenderedEmail:
    label = month_label(report.month_start)
    subject = f"{prefix} Energy report — {label}"
    images: dict[str, bytes] = {}

    text_lines = [subject, ""]

    if report.appliances:
        rows = ""
        for a in report.appliances:
            warn = " &#9888;" if a.has_gap else ""
            rows += (
                f'<tr><td style="{_CSS_TD}">{escape(a.device_name or "-")}</td>'
                f'<td style="{_CSS_TD}">{escape(a.room_name or "-")}</td>'
                f'<td style="{_CSS_TD}">{a.kwh_cur:.1f}</td>'
                f'<td style="{_CSS_TD}">{a.kwh_prev:.1f}</td>'
                f'<td style="{_CSS_TD}">{_delta_label(a)}</td>'
                f'<td style="{_CSS_TD}">{a.hours_unknown}{warn}</td></tr>'
            )
            text_lines.append(
                f"  - {a.device_name or '-'} ({a.room_name or '-'}): "
                f"{a.kwh_cur:.1f} kWh vs {a.kwh_prev:.1f} kWh ({_delta_label(a)})"
                + (f", {a.hours_unknown}h unmeasured" if a.has_gap else "")
            )
        table = (
            f'<table style="{_CSS_TABLE}"><tr>'
            f'<th style="{_CSS_TH}">Appliance</th><th style="{_CSS_TH}">Room</th>'
            f'<th style="{_CSS_TH}">{escape(label)}</th><th style="{_CSS_TH}">Previous</th>'
            f'<th style="{_CSS_TH}">Change</th><th style="{_CSS_TH}">Unmeasured h</th></tr>{rows}</table>'
        )
    else:
        table = _empty("No metered appliance data was recorded for this month.")
        text_lines.append("No metered appliance data was recorded for this month.")

    if report.total_delta_pct is not None:
        total_delta = (
            f"{'+' if report.total_delta_pct >= 0 else ''}"
            f"{report.total_delta_pct:.0f}% vs previous month"
        )
    elif report.prev_incomplete:
        total_delta = "previous month only partly recorded — not compared"
    else:
        total_delta = "no previous month to compare"
    headline = (
        f'<p style="margin:0 0 4px;font-size:26px;font-weight:600;">{report.total_kwh:.1f} kWh</p>'
        f'<p style="{_CSS_MUTED}">{escape(total_delta)}</p>'
    )
    text_lines.insert(2, f"Metered appliances: {report.total_kwh:.1f} kWh ({total_delta})")

    if chart_enabled and report.appliances:
        images["breakdown"] = render_bar_chart(
            [(a.device_name or str(a.device_id), a.kwh_cur) for a in report.appliances],
            title=f"Metered appliances — {label}",
            unit="kWh",
        )
    if chart_enabled and len(report.trend) > 1:
        images["trend"] = render_column_chart(
            [(m.month_local.strftime("%b"), m.kwh) for m in report.trend],
            title="Metered total by month",
            unit="kWh",
        )

    chart_html = "".join(
        f'<div style="{_CSS_CARD}"><img src="cid:{cid}" alt="chart" style="max-width:100%;height:auto;"></div>'
        for cid in images
    )

    metered = len(report.appliances)
    footnote = (
        f"Covers the {metered} metered smart plug{'s' if metered != 1 else ''} only — lighting, "
        "oven, boiler and every unmetered circuit are not included, so this is not a "
        "whole-home total. Plugs report only when their power changes, so a steady hour "
        "carries the last reported wattage forward."
    )
    text_lines.append("")
    text_lines.append(footnote)
    if report.gapped:
        gap = (
            "Under-counted: "
            + ", ".join(
                f"{a.device_name or a.device_id} ({a.hours_unknown}h)" for a in report.gapped
            )
            + f". These plugs reported nothing for longer than {CARRY_FORWARD_CAP_HOURS}h at a "
            "stretch, so those hours were left out rather than guessed."
        )
        text_lines.append(gap)
        footnote += f'</p><p style="{_CSS_MUTED}">&#9888; {escape(gap)}'

    html = (
        f'<html><body style="{_CSS_BODY}">'
        f'<div style="max-width:680px;margin:0 auto;">'
        f'{_card("Metered appliances — " + label, headline + table)}'
        f"{chart_html}"
        f'<p style="{_CSS_MUTED}">{footnote}</p>'
        f"</div></body></html>"
    )
    return RenderedEmail(subject=subject, html=html, text="\n".join(text_lines), images=images)
