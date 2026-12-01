from __future__ import annotations

from collections.abc import Sequence

from PIL import Image, ImageDraw, ImageFont

# Pillow rather than matplotlib: the two shapes here are rectangles, ticks and
# labels, and matplotlib would drag numpy/contourpy/fonttools/kiwisolver (~150 MB
# on arm64) into a Raspberry Pi image plus a font-cache write on first run in a
# fresh container. This module is a pure data -> bytes function, so swapping it
# later touches one file.

_BG = (255, 255, 255)
_INK = (33, 37, 41)
_MUTED = (134, 142, 150)
_GRID = (233, 236, 239)
_BAR = (13, 110, 253)

# Pillow's bundled font has no em dash, curly quote or degree sign — they draw as
# tofu boxes. Chart text is short and mechanical, so fold it to ASCII rather than
# shipping a font file. The HTML body keeps the real punctuation.
_ASCII_FOLD = {"—": "-", "–": "-", "’": "'", "‘": "'", "“": '"', "”": '"', "°": "deg", "×": "x", "…": "..."}


def _ascii(text: str) -> str:
    for bad, good in _ASCII_FOLD.items():
        text = text.replace(bad, good)
    return text.encode("ascii", "replace").decode("ascii")


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        # Scalable bundled font — no system font package needed (Pillow >= 10.1).
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - very old Pillow
        return ImageFont.load_default()


def _placeholder(width: int, height: int, message: str) -> bytes:
    img = Image.new("RGB", (width, height), _BG)
    draw = ImageDraw.Draw(img)
    draw.text((width // 2, height // 2), message, fill=_MUTED, font=_font(14), anchor="mm")
    return _encode(img)


def _encode(img: Image.Image) -> bytes:
    from io import BytesIO

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _nice_max(value: float) -> float:
    """A round number at or above `value`, so the axis label is readable."""
    if value <= 0:
        return 1.0
    step = 10 ** (len(str(int(value))) - 1)
    return float(((int(value) // step) + 1) * step)


def render_bar_chart(
    items: Sequence[tuple[str, float]],
    *,
    title: str,
    unit: str,
    width: int = 720,
    height: int = 360,
) -> bytes:
    """Horizontal bars, one per label. Used for the per-appliance breakdown."""
    if not items:
        return _placeholder(width, height, "No data for this period")

    img = Image.new("RGB", (width, height), _BG)
    draw = ImageDraw.Draw(img)
    draw.text((16, 14), _ascii(title), fill=_INK, font=_font(15))

    left, top, right = 160, 48, width - 70
    span = right - left
    row_h = max(18, (height - top - 24) // len(items))
    scale = _nice_max(max(v for _, v in items))

    for i, (label, value) in enumerate(items):
        y = top + i * row_h
        draw.text((left - 10, y + row_h // 2), _ascii(label)[:22], fill=_INK, font=_font(12), anchor="rm")
        bar_w = int(span * (value / scale)) if scale else 0
        draw.rectangle([left, y + 3, left + max(bar_w, 1), y + row_h - 6], fill=_BAR)
        draw.text(
            (left + bar_w + 8, y + row_h // 2),
            f"{value:.1f} {unit}",
            fill=_MUTED,
            font=_font(11),
            anchor="lm",
        )

    draw.line([left, top, left, top + len(items) * row_h], fill=_GRID)
    return _encode(img)


def render_column_chart(
    items: Sequence[tuple[str, float]],
    *,
    title: str,
    unit: str,
    width: int = 720,
    height: int = 300,
) -> bytes:
    """Vertical columns, one per label. Used for the month-by-month trend."""
    if not items:
        return _placeholder(width, height, "No data for this period")

    img = Image.new("RGB", (width, height), _BG)
    draw = ImageDraw.Draw(img)
    draw.text((16, 14), _ascii(title), fill=_INK, font=_font(15))

    left, top, bottom = 56, 52, height - 40
    right = width - 16
    plot_h = bottom - top
    scale = _nice_max(max(v for _, v in items))

    for frac in (0.0, 0.5, 1.0):
        y = bottom - int(plot_h * frac)
        draw.line([left, y, right, y], fill=_GRID)
        draw.text((left - 8, y), f"{scale * frac:.0f}", fill=_MUTED, font=_font(10), anchor="rm")

    slot = (right - left) / len(items)
    bar_w = max(8, int(slot * 0.45))
    for i, (label, value) in enumerate(items):
        cx = left + slot * (i + 0.5)
        h = int(plot_h * (value / scale)) if scale else 0
        draw.rectangle([cx - bar_w / 2, bottom - max(h, 1), cx + bar_w / 2, bottom], fill=_BAR)
        draw.text((cx, bottom - max(h, 1) - 6), f"{value:.0f}", fill=_MUTED, font=_font(10), anchor="ms")
        draw.text((cx, bottom + 8), _ascii(label)[:10], fill=_MUTED, font=_font(10), anchor="ma")

    draw.text((16, height - 16), f"{unit} per month", fill=_MUTED, font=_font(10))
    return _encode(img)
