"""Report renderer unit contracts (REPT-01..07, D-01..D-06)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from services.report import (
    ArticleParts,
    ReportStats,
    assign_anchors,
    build_markdown_report,
    build_references_html,
    build_stats,
    format_duration,
    render_report,
    render_report_from_run,
    slugify,
    split_article,
)

ARTICLE = """# Energia solar residencial

O relatório mapeia o estado da arte da geração residencial de energia solar no Brasil.

## Panorama técnico

A tecnologia domina [S1] e o custo cai [S2].

### Detalhe técnico

A eficiência varia por clima.

> **Destaque.** A queda de custo mudou o mercado.

> **Atenção.** O incentivo estadual varia.

| Tecnologia | Custo |
|------------|-------|
| Silício    | Alto  |
| Perovskita | Baixo |

## Panorama técnico

Segunda seção com o mesmo título.

## Referências

- [S1] Síntese de pesquisa — https://exemplo.local/a
- [S2] Orçamento explícito — https://exemplo.local/b
"""


class _Source:
    def __init__(self, sid: str, title: str, url: str) -> None:
        self.id = sid
        self.title = title
        self.url = url
        self.images: list[dict] = []


SOURCES = [
    _Source("S1", "Síntese de pesquisa", "https://exemplo.local/a"),
    _Source("S2", "Orçamento explícito", "https://exemplo.local/b"),
]


def test_split_article_extracts_title_body_and_references() -> None:
    parts = split_article(ARTICLE)
    assert parts.title == "Energia solar residencial"
    assert "## Panorama técnico" in parts.body_markdown
    assert "## Referências" not in parts.body_markdown
    assert "[S1]" in parts.references_markdown


def test_slugify_folds_pt_br_diacritics() -> None:
    assert slugify("Panorama técnico") == "panorama-tecnico"
    assert slugify("Economia e incentivos") == "economia-e-incentivos"
    assert slugify("!!!") == "secao"


def test_assign_anchors_suffixes_duplicates() -> None:
    html, entries = assign_anchors(
        "<h2>Mesmo título</h2><p>a</p><h2>Mesmo título</h2><h3>Mesmo título</h3>"
    )
    assert [entry.anchor for entry in entries] == [
        "mesmo-titulo",
        "mesmo-titulo-2",
        "mesmo-titulo-3",
    ]
    assert 'id="mesmo-titulo"' in html
    assert 'id="mesmo-titulo-2"' in html
    assert 'id="mesmo-titulo-3"' in html


def test_render_sanitizes_body_and_keeps_details() -> None:
    dirty = ARTICLE.replace(
        "A tecnologia domina",
        "<script>alert(1)</script><p onclick='x'>A tecnologia domina</p>",
    )
    html = render_report(article_markdown=dirty, sources=SOURCES, preset="blog")
    assert "<script>alert(1)</script>" not in html
    assert "onclick" not in html
    # the repository's own scroll-spy is the only script
    assert html.count("<script>") == 1


def test_render_links_citations_and_builds_anchors() -> None:
    html = render_report(article_markdown=ARTICLE, sources=SOURCES, preset="blog")
    assert '<sup class="cite"><a href="#S1" title="Síntese de pesquisa">1</a></sup>' in html
    assert '<li id="S1">' in html
    assert 'href="https://exemplo.local/a"' in html
    assert 'rel="noopener noreferrer"' in html


def test_render_maps_callouts_and_wraps_tables() -> None:
    html = render_report(article_markdown=ARTICLE, sources=SOURCES, preset="blog")
    assert 'class="callout callout--accent"' in html
    assert '<p class="callout__label">Destaque</p>' in html
    assert 'class="callout callout--warn"' in html
    assert '<p class="callout__label">Atenção</p>' in html
    assert 'class="table-wrap" tabindex="0" role="region"' in html


def test_render_toc_depth_follows_preset() -> None:
    for preset, expect_h3 in (("blog", False), ("technical", True), ("executive", False)):
        html = render_report(article_markdown=ARTICLE, sources=SOURCES, preset=preset)
        assert ('class="toc-h3"' in html) is expect_h3, preset


def test_render_lede_label_only_in_technical_and_executive() -> None:
    for preset, expect in (("blog", False), ("technical", True), ("executive", True)):
        html = render_report(article_markdown=ARTICLE, sources=SOURCES, preset=preset)
        assert ('<span class="lede-label">RESUMO EXECUTIVO</span>' in html) is expect, preset
    html = render_report(article_markdown=ARTICLE, sources=SOURCES, preset="blog")
    assert '<p class="lede">' in html


def test_render_stats_omits_unrecoverable_cells() -> None:
    stats = ReportStats(duration_ms=1500, rounds=1, queries=2, urls_analyzed=3, model=None, search_provider=None)
    html = render_report(article_markdown=ARTICLE, sources=SOURCES, preset="blog", stats=stats)
    assert "DURAÇÃO" in html and "RODADAS" in html
    assert "MODELO" not in html and "PROVEDOR DE BUSCA" not in html
    assert html.count('class="stat"') == 4


def test_format_duration_pt_br() -> None:
    assert format_duration(12_400) == "12,4 s"
    assert format_duration(62_000) == "1 min 02 s"


def test_render_partial_notice_and_empty_state() -> None:
    html = render_report(
        article_markdown=ARTICLE,
        sources=SOURCES,
        preset="blog",
        partial_reason="Limite diário de chamadas LLM atingido (45) — resultado parcial mantido",
    )
    assert "Atenção" in html
    assert "Limite diário" in html

    empty = render_report(
        article_markdown="# Só título\n\n## Referências\n\n- [S1] x — https://exemplo.local/a\n",
        sources=SOURCES,
        preset="blog",
        run_id="20260101-000000-abcdef12",
    )
    assert "Nenhuma seção foi escrita." in empty
    assert "data/runs/20260101-000000-abcdef12/" in empty


def test_render_hero_from_local_image_bytes(tmp_path: Path) -> None:
    import base64

    image_url = "https://exemplo-offline.local/imagens/fig-sintese.png"
    source = _Source("S1", "Fonte", "https://exemplo.local/a")
    source.images = [{
        "url": image_url,
        "caption": "Figura de exemplo",
        "credit_url": "https://exemplo.local/a",
    }]
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    (images_dir / "hero.png").write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
        )
    )
    (images_dir / "index.json").write_text(
        json.dumps({image_url: "hero.png"}), encoding="utf-8"
    )

    html = render_report(
        article_markdown=ARTICLE,
        sources=[source],
        preset="blog",
        run_dir=tmp_path,
        fixtures_root=tmp_path,
    )
    assert 'src="data:image/png;base64,' in html
    assert "Crédito: exemplo.local" in html

    without = render_report(
        article_markdown=ARTICLE,
        sources=[source],
        preset="blog",
        images_enabled=False,
        fixtures_root=tmp_path,
    )
    assert "<figure" not in without


def test_build_references_html_empty_registry() -> None:
    html = build_references_html([])
    assert "(nenhuma fonte registrada nesta execução)" in html
    assert "<ol>" not in html


def test_markdown_export_has_toc_and_references() -> None:
    parts = split_article(ARTICLE)
    payload = build_markdown_report(parts, SOURCES, ReportStats(duration_ms=1000))
    assert "## Índice" in payload
    assert "(#panorama-tecnico)" in payload
    assert "- [S1] Síntese de pesquisa — https://exemplo.local/a" in payload
    assert "## Referências" in payload


def test_build_stats_counts_rounds_and_searches(tmp_path: Path) -> None:
    events = [
        {"stage": "scope", "model": "", "calls": 1, "duration_ms": 100},
        {"stage": "round", "model": "TavilySearch", "calls": 1, "duration_ms": 10},
        {"stage": "round", "model": "TavilySearch", "calls": 1, "duration_ms": 10},
        {"stage": "round", "model": "", "calls": 2, "duration_ms": 900},
    ]
    (tmp_path / "trace.json").write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8"
    )

    class _Settings:
        llm_model = ""

    class _Ctx:
        run_dir = tmp_path
        analyzed_urls = {"a", "b"}
        settings = _Settings()

    stats = build_stats(_Ctx(), "TavilySearch")
    assert stats.rounds == 1
    assert stats.queries == 2
    assert stats.duration_ms == 1020
    assert stats.urls_analyzed == 2
    assert stats.model is None


def test_render_report_from_run_rehydrates_artifacts(tmp_path: Path) -> None:
    (tmp_path / "article.md").write_text(ARTICLE, encoding="utf-8")
    (tmp_path / "sources.json").write_text(
        json.dumps([
            {"id": "S1", "url": "https://exemplo.local/a", "normalized": "https://exemplo.local/a",
             "title": "Síntese de pesquisa", "content": "", "images": []},
            {"id": "S2", "url": "https://exemplo.local/b", "normalized": "https://exemplo.local/b",
             "title": "Orçamento explícito", "content": "", "images": []},
        ]),
        encoding="utf-8",
    )
    (tmp_path / "trace.json").write_text("", encoding="utf-8")
    html = render_report_from_run(tmp_path, preset="technical")
    assert "Energia solar residencial" in html
    assert 'data-preset="technical"' in html
