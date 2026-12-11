"""Article assembly + the Phase-2 manifest check (SRC-03 slice, BUDG-03).

`assemble_article` is the pipeline's product surface: it turns the run's
validated pieces — the briefing (title), the executive summary paragraph
(the lead block, produced by the polish stage's summary pass), the
polished section chapters, and the source registry — into the final
`article.md` inside the run folder. Headless output ENDS here: HTML/PDF/
DOCX rendering is Phase 3's boundary (REPT rendering; the export stage
tag stays reserved per D-15).

References contract (SRC-03 formatting slice, T-02-01 mitigated by
construction): the references section is written ONLY from registry
entries — URLs the run's search/registry path actually returned, in
first-registration order with their stable S-ids and titles. A URL the
run did not return cannot appear: the registry only ever contains
registered search results (D-12), so fabricated-URL insertion is
impossible without a registry row to ride on. The deterministic
citations verifier (invalid [Sx] removed + logged, references refined to
cited∩registry) is plan 06's `services/citations.py` — here the [Sx]
body flows through INTACT (never renumbered, never stripped) so the
verifier audits the same bytes the reader will see.

`confirm_phase2_manifest` is the runner's closing check (BUDG-03): the
complete Phase-2 artifact set for `data/runs/<id>/` is trace.json,
sources.json, plan.json and article.md. The runner records the closing
trace event; this helper reports which artifacts (if any) are missing so
the degradation is observable in the artifact itself (T-02-04) — the
Phase-3 export stage extends this same hook with the report.* files.

Models-own-persistence posture: this service writes article.md itself
(atomic temp+os.replace, mirroring the registry's sources.json write) —
no DAO layer anywhere.
"""

from __future__ import annotations

import os
from pathlib import Path

# The complete Phase-2 per-run artifact set (BUDG-03; report.* join later
# phases through the export stage — D-15 vocabulary stays reserved).
PHASE2_MANIFEST = ("trace.json", "sources.json", "plan.json", "article.md")

# The Phase-3 report set (D-07): the export stage extends — never replaces —
# the Phase-2 manifest. `report.pdf` is the only artifact whose absence can
# be an EXPECTED degradation (Pango missing), not a broken run.
REPORT_MANIFEST = ("report.html", "report.md", "report.docx", "report.pdf")
FULL_MANIFEST = PHASE2_MANIFEST + REPORT_MANIFEST

# Deterministic pt-BR product strings (fail-closed convention, test-locked).
R_REFERENCES_HEADING = "## Referências"
R_NO_SOURCES = "- (nenhuma fonte registrada nesta execução)"
R_TITLE_FALLBACK = "Relatório de pesquisa profunda"


def _title(briefing, topic: str) -> str:
    """The article's front-matter title: the briefing's objective, else the
    run topic, else the deterministic pt-BR fallback (partial runs still
    get a title — never a blank h1)."""
    if briefing is not None and str(getattr(briefing, "objective", "")).strip():
        return briefing.objective.strip()
    if topic.strip():
        return topic.strip()
    return R_TITLE_FALLBACK


def _references(registry) -> list[str]:
    """One markdown line per registered source, in first-registration
    order: S-id + title + URL. ONLY registry rows appear — a URL the run
    did not return has no row and therefore no line (T-02-01)."""
    sources = registry.list() if registry is not None else []
    if not sources:
        return [R_NO_SOURCES]
    return [
        f"- [{source.id}] {source.title.strip() or source.url} — {source.url}"
        for source in sources
    ]


def assemble_article(
    briefing,
    sections,
    references_source_registry,
    artifacts_dir,
    *,
    executive_summary: str = "",
    topic: str = "",
) -> str:
    """Assemble and persist article.md; return the article text.

    Shape, top to bottom: the h1 title (from the briefing/topic), the
    executive summary as the lead block (plain markdown text at the top —
    styled rendering is Phase 3's concern), the polished section chapters
    with their [Sx] citations INTACT, and the references section built
    exclusively from the registry's returned URLs in registration order.

    `sections` accepts the polished draft as one markdown string (the
    polish stage's dedupe output) or a chapter list (pre-polish drafts);
    a list joins with the chapter separator exactly like the writer's
    draft persistence, so both call shapes produce identical bytes.
    """
    body = "\n\n".join(sections) if isinstance(sections, (list, tuple)) else str(sections)
    blocks = [f"# {_title(briefing, topic)}"]
    summary = (executive_summary or "").strip()
    if summary:
        blocks.append(summary)
    if body.strip():
        blocks.append(body.strip())
    blocks.append("\n".join([R_REFERENCES_HEADING, *_references(references_source_registry)]))
    article = "\n\n".join(blocks) + "\n"

    path = Path(artifacts_dir) / "article.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(article, encoding="utf-8")
    os.replace(tmp, path)  # atomic: readers never see a half-written file
    return article


def confirm_phase2_manifest(run_dir) -> list[str]:
    """Return the Phase-2 artifact names MISSING from the run folder.

    Empty list = the manifest is complete (the runner records the closing
    event with no warning). Any missing name is the observable
    degradation the closing event's warning carries (T-02-04) — never a
    crash, never a silent gap.
    """
    folder = Path(run_dir)
    return [name for name in PHASE2_MANIFEST if not (folder / name).is_file()]


def confirm_full_manifest(run_dir) -> tuple[list[str], list[str]]:
    """Return (missing, degraded) for the complete per-run manifest (D-07).

    `missing` lists every absent artifact EXCEPT `report.pdf`; `degraded`
    lists `report.pdf` when it is absent — the documented Pango degradation,
    which is an expected absence (warning + print instructions), never a
    broken manifest. This extends `confirm_phase2_manifest` rather than
    replacing it: the Phase-2 set stays the runner's closing contract.
    """
    folder = Path(run_dir)
    missing = [
        name
        for name in FULL_MANIFEST
        if name != "report.pdf" and not (folder / name).is_file()
    ]
    degraded = ["report.pdf"] if not (folder / "report.pdf").is_file() else []
    return missing, degraded
