"""Citation verifier matrix — services/citations.py (02-06 Task 1, SRC-03).

The deterministic, code-only verifier behind the product's core value:

- `verify` audits every `[Sx]` against the registry: valid occurrences,
  invalid occurrences, counts — a registry row IS the whitelist (D-12);
- `strip_invalid_citations` removes ONLY the offending tokens (the
  sentence text around them stays verbatim; ids never renumbered) and
  returns one pt-BR warning line per removed occurrence;
- `rebuild_references` regenerates the references section exclusively
  from registry rows in first-registration order (titles included,
  URLs exactly as returned — T-02-01) and REPLACES any previously
  written block rather than appending a twin;
- a fully-cited article passes through byte-identical (verify leaves a
  well-formed assembled article untouched).

Unit level uses in-memory registries and assembled articles only: no
network, no provider, no fixture transcript.
"""

from __future__ import annotations


def _registry(rows: list[tuple[str, str]]):
    """In-memory registry from (url, title) pairs — registration order."""
    from app.models.source import SourceRegistry

    registry = SourceRegistry(None)
    for url, title in rows:
        registry.register(url, title=title)
    return registry


def _three_source_registry():
    return _registry(
        [
            ("https://exemplo.com/painel", "Painéis no Brasil"),
            ("https://exemplo.com/incentivo?utm_source=news", "Incentivos municipais"),
            ("https://exemplo.com/barreira", "Barreiras regulatórias"),
        ]
    )


# ---------- verify(): the audit ----------


def test_verify_splits_valid_and_invalid_occurrences() -> None:
    from services.citations import verify

    registry = _three_source_registry()
    article = (
        "# Título\n\nTexto [S1] e [S2] de novo [S2], com uma inválida [S9]."
    )
    audit = verify(article, registry)
    assert audit.valid_occurrences == ("S1", "S2", "S2")
    assert audit.invalid_occurrences == ("S9",)
    assert audit.total_occurrences == 4
    assert audit.valid_count == 3
    assert audit.invalid_count == 1
    assert audit.distinct_valid_ids == ("S1", "S2")


def test_verify_counts_the_empty_article_as_zero() -> None:
    from services.citations import verify

    audit = verify("Nenhuma citação aqui.", _three_source_registry())
    assert audit.total_occurrences == 0
    assert audit.valid_occurrences == ()
    assert audit.invalid_occurrences == ()


# ---------- strip_invalid_citations(): removal-only ----------


def test_strip_removes_only_the_offending_tokens() -> None:
    from services.citations import strip_invalid_citations

    registry = _three_source_registry()
    article = "A afirmação [S9] segue no meio da frase com a válida [S1]."
    result = strip_invalid_citations(article, registry)
    assert "[S9]" not in result.text
    assert "S9" not in result.text  # the token is gone, not just unbracketed
    assert "[S1]" in result.text  # valid citations survive untouched
    assert "A afirmação" in result.text  # the sentence text around stays
    assert "segue no meio da frase com a válida" in result.text
    assert result.removed == ("S9",)


def test_strip_no_invalid_citations_is_a_passthrough() -> None:
    from services.citations import strip_invalid_citations, verify

    registry = _three_source_registry()
    article = "Corpo com [S1], [S2] e [S3] — todas registradas."
    assert verify(article, registry).invalid_count == 0
    result = strip_invalid_citations(article, registry)
    assert result.text == article  # byte-identical: nothing to remove
    assert result.removed == ()
    assert result.warnings == ()


def test_strip_logs_one_pt_br_warning_line_per_occurrence() -> None:
    from services.citations import R_CITATION_REMOVED, strip_invalid_citations

    registry = _three_source_registry()
    article = "Uma [S8], outra [S9] e de novo [S8] — todas fora do registro."
    result = strip_invalid_citations(article, registry)
    assert result.removed == ("S8", "S9", "S8")  # order of appearance, repeats kept
    assert result.warnings == (
        R_CITATION_REMOVED.format(sid="S8"),
        R_CITATION_REMOVED.format(sid="S9"),
        R_CITATION_REMOVED.format(sid="S8"),
    )
    assert result.text.count("[S8]") == 0


# ---------- rebuild_references(): registry-only rows, no twins ----------


def test_rebuild_rows_are_registry_rows_in_registration_order() -> None:
    from services.citations import rebuild_references

    registry = _three_source_registry()
    article = rebuild_references("Corpo qualquer.", registry)
    assert article == (
        "Corpo qualquer.\n\n"
        "## Referências\n"
        "- [S1] Painéis no Brasil — https://exemplo.com/painel\n"
        "- [S2] Incentivos municipais — https://exemplo.com/incentivo?utm_source=news\n"
        "- [S3] Barreiras regulatórias — https://exemplo.com/barreira\n"
    )  # registration order, titles, the URL EXACTLY as returned (D-12)


def test_rebuild_replaces_a_previous_block_never_twins() -> None:
    from services.citations import rebuild_references

    registry = _three_source_registry()
    stale = (
        "## Corpo\n\nTexto [S1].\n\n"
        "## Referências\n"
        "- [S9] Fonte fabricada — https://fabricada.example.com/nao-retornada\n"
    )
    article = rebuild_references(stale, registry)
    assert article.count("## Referências") == 1  # exactly one section
    assert "fabricada" not in article  # the stale row is REPLACED, not kept
    assert "https://fabricada.example.com/nao-retornada" not in article
    assert article.endswith(
        "## Referências\n"
        "- [S1] Painéis no Brasil — https://exemplo.com/painel\n"
        "- [S2] Incentivos municipais — https://exemplo.com/incentivo?utm_source=news\n"
        "- [S3] Barreiras regulatórias — https://exemplo.com/barreira\n"
    )
    assert article.startswith("## Corpo\n\nTexto [S1].")  # body untouched


def test_rebuild_on_an_empty_registry_uses_the_deterministic_line() -> None:
    from services.citations import rebuild_references
    from services.article import R_NO_SOURCES

    article = rebuild_references("Corpo.", _registry([]))
    assert article.endswith(f"## Referências\n{R_NO_SOURCES}\n")


def test_rebuild_of_a_well_formed_assembly_is_byte_identical(tmp_path) -> None:
    """The verify stage must leave a correct assembled article untouched:
    strip (nothing to remove) + rebuild produce the same bytes
    `services.article.assemble_article` wrote (references stability)."""
    from services.article import assemble_article
    from services.citations import rebuild_references, strip_invalid_citations
    from app.models.schemas import Briefing

    briefing = Briefing(
        objective="Mapear a energia solar residencial",
        audience="gestoras técnicas",
        scope="Entra: custo. Fora: comercial.",
    )
    registry = _three_source_registry()
    chapters = ["## Panorama técnico\n\nTexto com [S1].", "## Economia\n\nTexto [S2]."]
    assembled = assemble_article(
        briefing, chapters, registry, tmp_path, topic="energia"
    )
    result = strip_invalid_citations(assembled, registry)
    assert result.removed == ()
    rebuilt = rebuild_references(result.text, registry)
    assert rebuilt == assembled  # idempotent: identical bytes in, identical out

