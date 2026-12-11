"""Report rendering expands chart/section-image tokens into trusted figures."""

from __future__ import annotations

import json
from pathlib import Path

from services.report import render_report


class _Source:
    def __init__(self, sid, title, url, images=None):
        self.id = sid
        self.title = title
        self.url = url
        self.images = images or []


def _write_chart(run_dir: Path) -> None:
    charts = run_dir / "charts"
    charts.mkdir(parents=True)
    (charts / "chart-1.svg").write_text("<svg><title>Custo</title></svg>", encoding="utf-8")
    (charts / "index.json").write_text(
        json.dumps({
            "chart-1.svg": {
                "title": "Custo",
                "caption": "Custo por ano",
                "source_id": "S1",
                "source_url": "https://exemplo.local/custos",
            }
        }),
        encoding="utf-8",
    )


def test_chart_token_becomes_inline_svg_figure(tmp_path):
    _write_chart(tmp_path)
    article = "# Relatório\n\n## Custos\n\nTexto.\n\n[[CHART:chart-1.svg]]\n"
    html = render_report(
        article_markdown=article,
        sources=[_Source("S1", "Custos", "https://exemplo.local/custos")],
        preset="blog",
        run_dir=tmp_path,
    )
    assert "data:image/svg+xml;base64," in html
    assert "Custo por ano" in html
    assert "https://exemplo.local/custos" in html
    assert "[[CHART:" not in html


def test_section_image_token_becomes_figure_with_credit(tmp_path):
    image_url = "https://exemplo.local/img.png"
    images = tmp_path / "images"
    images.mkdir()
    (images / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (images / "index.json").write_text(json.dumps({image_url: "hero.png"}), encoding="utf-8")
    source = _Source(
        "S1",
        "Custos",
        "https://exemplo.local/custos",
        [{"url": image_url, "caption": "Painéis", "credit_url": "https://exemplo.local/custos"}],
    )
    article = "# Relatório\n\n## Custos\n\nTexto.\n\n[[SECTION_IMAGE:S1]]\n"
    html = render_report(article_markdown=article, sources=[source], preset="blog", run_dir=tmp_path)
    assert "data:image/png;base64," in html
    assert "Painéis" in html
    assert "[[SECTION_IMAGE:" not in html


def test_missing_chart_artifact_drops_token_without_figure(tmp_path):
    article = "# Relatório\n\n## Custos\n\nTexto.\n\n[[CHART:chart-9.svg]]\n"
    html = render_report(article_markdown=article, sources=[], preset="blog", run_dir=tmp_path)
    assert "[[CHART:" not in html
    assert "data:image/svg+xml" not in html
