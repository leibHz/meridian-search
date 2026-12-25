"""Chart builder — the model supplies type + data + source, code draws the SVG.

No LLM-generated SVG and no external JS library: `ChartSpec` is validated
(lengths, finite numbers, kind whitelist, mandatory source) and `build_chart`
renders a self-contained inline SVG with the source URL in the caption. All
text is XML-escaped, so a crafted label cannot break the report.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from html import escape

_KINDS = ("bar", "line", "pie")


class ChartError(ValueError):
    """Invalid chart specification (shape, values or missing source)."""


@dataclass(frozen=True)
class ChartSpec:
    kind: str
    title: str
    labels: list[str]
    values: list[float]
    source_id: str
    source_url: str
    unit: str = ""

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ChartError(f"tipo de gráfico desconhecido: {self.kind!r}")
        if not self.source_id or not self.source_url:
            raise ChartError("gráfico exige source_id e source_url da evidência")
        if not self.labels or len(self.labels) != len(self.values):
            raise ChartError("labels e values precisam ter o mesmo tamanho")
        if len(self.labels) > 24:
            raise ChartError("máximo de 24 pontos por gráfico")
        for value in self.values:
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ChartError("values precisam ser números finitos")


def _scale(values: list[float], height: float) -> list[float]:
    low = min(values + [0.0])
    high = max(values)
    span = (high - low) or 1.0
    return [(value - low) / span * height for value in values]


def _frame(title: str, inner: str, source_url: str, width: int = 640, height: int = 360) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="{escape(title, quote=True)}">'
        f'<title>{escape(title)}</title>'
        f'<rect width="{width}" height="{height}" fill="#111111" rx="12"/>'
        f'<text x="24" y="34" fill="#F2F2F2" font-family="monospace" font-size="16">{escape(title)}</text>'
        f"{inner}"
        f'<text x="24" y="{height - 14}" fill="#8A8A8A" font-family="monospace" font-size="11">'
        f'Fonte: {escape(source_url)}</text></svg>'
    )


def _bar(spec: ChartSpec) -> str:
    values = list(spec.values)
    heights = _scale(values, 200.0)
    width = max(int(520 / len(values)), 24)
    parts = []
    for index, (label, value, bar_height) in enumerate(zip(spec.labels, values, heights)):
        x = 40 + index * width
        y = 250 - bar_height
        parts.append(
            f'<rect x="{x}" y="{y:.1f}" width="{width - 12}" height="{bar_height:.1f}" fill="#E6E6E6" rx="3"/>'
        )
        parts.append(
            f'<text x="{x}" y="270" fill="#B8B8B8" font-family="monospace" font-size="11">{escape(str(label))}</text>'
        )
        parts.append(
            f'<text x="{x}" y="{y - 6:.1f}" fill="#F2F2F2" font-family="monospace" font-size="11">{value:g}</text>'
        )
    if spec.unit:
        parts.append(
            f'<text x="24" y="56" fill="#8A8A8A" font-family="monospace" font-size="12">{escape(spec.unit)}</text>'
        )
    return _frame(spec.title, "".join(parts), spec.source_url)


def _line(spec: ChartSpec) -> str:
    heights = _scale(list(spec.values), 200.0)
    step = 520 / max(len(heights) - 1, 1)
    points = [(40 + index * step, 250 - height) for index, height in enumerate(heights)]
    polyline = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    parts = [f'<polyline points="{polyline}" fill="none" stroke="#E6E6E6" stroke-width="2"/>']
    for (x, y), label, value in zip(points, spec.labels, spec.values):
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#E6E6E6"/>')
        parts.append(
            f'<text x="{x - 10:.1f}" y="270" fill="#B8B8B8" font-family="monospace" font-size="11">{escape(str(label))}</text>'
        )
        parts.append(
            f'<text x="{x - 10:.1f}" y="{y - 8:.1f}" fill="#F2F2F2" font-family="monospace" font-size="11">{value:g}</text>'
        )
    return _frame(spec.title, "".join(parts), spec.source_url)


def _pie(spec: ChartSpec) -> str:
    total = sum(abs(value) for value in spec.values) or 1.0
    parts = []
    start_angle = -90.0
    cx, cy, radius = 180, 160, 110
    for label, value in zip(spec.labels, spec.values):
        fraction = abs(value) / total
        end_angle = start_angle + fraction * 360.0
        large = 1 if end_angle - start_angle > 180 else 0
        x1 = cx + radius * math.cos(math.radians(start_angle))
        y1 = cy + radius * math.sin(math.radians(start_angle))
        x2 = cx + radius * math.cos(math.radians(end_angle))
        y2 = cy + radius * math.sin(math.radians(end_angle))
        shade = 230 - int(fraction * 120)
        parts.append(
            f'<path d="M{cx},{cy} L{x1:.1f},{y1:.1f} A{radius},{radius} 0 {large} 1 {x2:.1f},{y2:.1f} Z" '
            f'fill="rgb({shade},{shade},{shade})"/>'
        )
        start_angle = end_angle
    legend = []
    for index, (label, value) in enumerate(zip(spec.labels, spec.values)):
        legend.append(
            f'<text x="340" y="{100 + index * 22}" fill="#B8B8B8" font-family="monospace" font-size="12">'
            f'{escape(str(label))}: {value:g}</text>'
        )
    return _frame(spec.title, "".join(parts) + "".join(legend), spec.source_url)


def build_chart(spec: ChartSpec) -> str:
    """Validate and render the inline SVG for a chart specification."""
    if spec.kind == "bar":
        return _bar(spec)
    if spec.kind == "line":
        return _line(spec)
    return _pie(spec)
