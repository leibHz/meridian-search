"""Raster (PNG) chart output for DOCX export."""

from __future__ import annotations

import io

from PIL import Image

from services.charts import ChartSpec
from services.charts_raster import chart_png


def test_bar_chart_png_is_a_real_png():
    spec = ChartSpec(
        kind="bar",
        title="Custo",
        labels=["2023", "2024"],
        values=[4.2, 3.8],
        unit="R$ mil",
        source_id="S1",
        source_url="https://exemplo.local/custos",
    )
    data = chart_png(spec)
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "PNG"
        assert image.width > 0 and image.height > 0


def test_line_and_pie_pngs_render():
    for kind in ("line", "pie"):
        data = chart_png(
            ChartSpec(kind=kind, title="Série", labels=["a", "b"], values=[1.0, 2.0], source_id="S1", source_url="https://x")
        )
        assert data.startswith(b"\x89PNG")
