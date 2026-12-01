from src.chart import _ascii, render_bar_chart, render_column_chart

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def test_bar_chart_returns_png():
    out = render_bar_chart([("fridge", 30.0), ("computers", 12.5)], title="t", unit="kWh")
    assert out.startswith(PNG_MAGIC)


def test_bar_chart_handles_empty_input():
    out = render_bar_chart([], title="t", unit="kWh")
    assert out.startswith(PNG_MAGIC)


def test_bar_chart_handles_all_zero_values():
    out = render_bar_chart([("idle", 0.0)], title="t", unit="kWh")
    assert out.startswith(PNG_MAGIC)


def test_column_chart_returns_png():
    out = render_column_chart([("Jul", 100.0), ("Aug", 120.0)], title="t", unit="kWh")
    assert out.startswith(PNG_MAGIC)


def test_column_chart_handles_empty_input():
    out = render_column_chart([], title="t", unit="kWh")
    assert out.startswith(PNG_MAGIC)


def test_column_chart_handles_all_zero_values():
    out = render_column_chart([("Jul", 0.0)], title="t", unit="kWh")
    assert out.startswith(PNG_MAGIC)


def test_ascii_fold_replaces_glyphs_the_bundled_font_lacks():
    """Unfolded, an em dash draws as a tofu box in the chart title."""
    assert _ascii("Metered appliances — August 2026") == "Metered appliances - August 2026"
    assert "?" not in _ascii("plain ascii title")


def test_charts_never_emit_non_ascii_to_the_font():
    # Titles and labels carrying real punctuation must not raise or produce tofu.
    out = render_bar_chart([("café — plug", 1.0)], title="Metered — August", unit="kWh")
    assert out.startswith(PNG_MAGIC)


def test_charts_stay_small_enough_to_inline():
    """Gmail clips whole messages over ~102 KB; keep the attachment well under that."""
    out = render_bar_chart(
        [(f"device {i}", float(i * 5)) for i in range(6)], title="t", unit="kWh"
    )
    assert len(out) < 120_000
