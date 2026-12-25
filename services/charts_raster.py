"""PNG twin of services/charts.py, for DOCX export.

Same validated `ChartSpec`, rendered with Pillow (no SVG converter and no
system dependencies). The SVG stays the report's presentation; the PNG is what
Word can embed. Text uses Pillow's bundled DejaVu font.
"""

from __future__ import annotations

import io
import math

from PIL import Image, ImageDraw, ImageFont

from services.charts import ChartSpec

_WIDTH, _HEIGHT = 640, 360
_BG = "#FFFFFF"
_INK = "#111111"
_MUTED = "#555555"
_BAR = "#2F6FED"


def _font(size: int):
    return ImageFont.load_default(size=size)


def _scale(values: list[float], height: float) -> list[float]:
    low = min(values + [0.0])
    high = max(values)
    span = (high - low) or 1.0
    return [(value - low) / span * height for value in values]


def _canvas(title: str, source_url: str) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("RGB", (_WIDTH, _HEIGHT), _BG)
    draw = ImageDraw.Draw(image)
    draw.text((24, 18), title, fill=_INK, font=_font(18))
    draw.text((24, _HEIGHT - 24), f"Fonte: {source_url}", fill=_MUTED, font=_font(11))
    return image, draw


def _bar(spec: ChartSpec) -> Image.Image:
    image, draw = _canvas(spec.title, spec.source_url)
    heights = _scale(list(spec.values), 200.0)
    width = max(int(520 / len(heights)), 24)
    for index, (label, value, bar_height) in enumerate(zip(spec.labels, spec.values, heights)):
        x = 40 + index * width
        y = 260 - bar_height
        draw.rectangle([x, y, x + width - 12, 260], fill=_BAR)
        draw.text((x, 268), str(label), fill=_MUTED, font=_font(11))
        draw.text((x, y - 16), f"{value:g}", fill=_INK, font=_font(11))
    if spec.unit:
        draw.text((24, 46), spec.unit, fill=_MUTED, font=_font(12))
    return image


def _line(spec: ChartSpec) -> Image.Image:
    image, draw = _canvas(spec.title, spec.source_url)
    heights = _scale(list(spec.values), 200.0)
    step = 520 / max(len(heights) - 1, 1)
    points = [(40 + index * step, 260 - height) for index, height in enumerate(heights)]
    draw.line(points, fill=_BAR, width=2)
    for (x, y), label, value in zip(points, spec.labels, spec.values):
        draw.ellipse([x - 4, y - 4, x + 4, y + 4], fill=_BAR)
        draw.text((x - 10, 268), str(label), fill=_MUTED, font=_font(11))
        draw.text((x - 10, y - 18), f"{value:g}", fill=_INK, font=_font(11))
    return image


def _pie(spec: ChartSpec) -> Image.Image:
    image, draw = _canvas(spec.title, spec.source_url)
    total = sum(abs(value) for value in spec.values) or 1.0
    start = -90.0
    center = (180, 170)
    radius = 100
    shades = ("#2F6FED", "#6C8CEB", "#9AB0F0", "#C2CFF5", "#E0E6FA", "#8A8A8A")
    for index, (label, value) in enumerate(zip(spec.labels, spec.values)):
        end = start + abs(value) / total * 360.0
        draw.pieslice(
            [center[0] - radius, center[1] - radius, center[0] + radius, center[1] + radius],
            start=start,
            end=end,
            fill=shades[index % len(shades)],
        )
        start = end
    for index, (label, value) in enumerate(zip(spec.labels, spec.values)):
        draw.text((340, 90 + index * 24), f"{label}: {value:g}", fill=_INK, font=_font(12))
    return image


def chart_png(spec: ChartSpec) -> bytes:
    """Render the chart as PNG bytes (bar/line/pie)."""
    image = _bar(spec) if spec.kind == "bar" else _line(spec) if spec.kind == "line" else _pie(spec)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
