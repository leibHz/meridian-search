"""Article assembly contracts (SRC-03, BUDG-03) — pure unit level.

`assemble_article` is the product surface: title, executive-summary lead,
chapters with citations intact, and a references section built ONLY from
registry rows in first-registration order. No provider and no network.
"""

from __future__ import annotations

from pathlib import Path

from app.models.schemas import Briefing
from app.models.source import SourceRegistry
from services.article import (
    R_NO_SOURCES,
    R_REFERENCES_HEADING,
    R_TITLE_FALLBACK,
    assemble_article,
    confirm_full_manifest,
    confirm_phase2_manifest,
)


def _briefing(objective: str = "Mapear energia solar residencial") -> Briefing:
    return Briefing(
        objective=objective,
        audience="gestoras técnicas",
        scope="Entra: custo. Fora: geração comercial.",
    )


def _registry(*rows: tuple[str, str]) -> SourceRegistry:
    registry = SourceRegistry(None)
    for url, title in rows:
        registry.register(url, title=title)
    return registry


def test_title_prefers_briefing_then_topic_then_fallback(tmp_path: Path) -> None:
    registry = _registry()
    with_briefing = assemble_article(
        _briefing("Objetivo do briefing"), [], registry, tmp_path, topic="tema"
    )
    assert with_briefing.startswith("# Objetivo do briefing\n")

    without_briefing = assemble_article(None, [], registry, tmp_path, topic="tema")
    assert without_briefing.startswith("# tema\n")

    fallback = assemble_article(None, [], registry, tmp_path, topic="  ")
    assert fallback.startswith(f"# {R_TITLE_FALLBACK}\n")


def test_references_come_only_from_registry_in_registration_order(
    tmp_path: Path,
) -> None:
    registry = _registry(
        ("https://exemplo.local/a", "Fonte A"),
        ("https://exemplo.local/b", ""),
    )
    article = assemble_article(_briefing(), ["## Seção\n\nTexto [S1]."], registry, tmp_path)
    references = article.split(R_REFERENCES_HEADING, 1)[1]
    lines = [line for line in references.strip().splitlines() if line]
    assert lines == [
        "- [S1] Fonte A — https://exemplo.local/a",
        "- [S2] https://exemplo.local/b — https://exemplo.local/b",
    ]


def test_empty_registry_gets_the_deterministic_no_sources_line(
    tmp_path: Path,
) -> None:
    article = assemble_article(_briefing(), ["## Seção\n\nSem fontes."], None, tmp_path)
    assert R_NO_SOURCES in article


def test_executive_summary_is_the_lead_block(tmp_path: Path) -> None:
    article = assemble_article(
        _briefing(),
        ["## Seção\n\nCorpo."],
        _registry(),
        tmp_path,
        executive_summary="Resumo executivo em uma frase.",
    )
    assert article.index("Resumo executivo") < article.index("## Seção")


def test_sections_list_and_string_produce_identical_bytes(tmp_path: Path) -> None:
    registry = _registry(("https://exemplo.local/a", "Fonte A"))
    chapters = ["## Um\n\nTexto [S1].", "## Dois\n\nMais texto."]
    as_list = assemble_article(_briefing(), chapters, registry, tmp_path / "list")
    as_string = assemble_article(
        _briefing(), "\n\n".join(chapters), registry, tmp_path / "string"
    )
    assert as_list == as_string


def test_article_is_persisted_atomically(tmp_path: Path) -> None:
    article = assemble_article(_briefing(), ["## Seção\n\nTexto."], _registry(), tmp_path)
    path = tmp_path / "article.md"
    assert path.read_text(encoding="utf-8") == article
    assert not (tmp_path / "article.md.tmp").exists()


def test_manifests_report_missing_and_degraded_artifacts(tmp_path: Path) -> None:
    assert set(confirm_phase2_manifest(tmp_path)) == {
        "trace.json", "sources.json", "plan.json", "article.md",
    }
    for name in ("trace.json", "sources.json", "plan.json", "article.md",
                 "report.html", "report.md", "report.docx"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    missing, degraded = confirm_full_manifest(tmp_path)
    assert missing == []
    assert degraded == ["report.pdf"]
    assert confirm_phase2_manifest(tmp_path) == []
    (tmp_path / "report.pdf").write_text("%PDF", encoding="utf-8")
    assert confirm_full_manifest(tmp_path) == ([], [])
