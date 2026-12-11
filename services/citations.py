"""Citation verifier — deterministic CODE, never an LLM (SRC-03, D-12, T-02-01).

The product's core value proposition lives in this module: every `[Sx]`
token in the assembled article is checked against the run's source
registry BY CODE — LLM-only citation checking was explicitly rejected by
the requirements, and the deterministic tests pin the behavior every live
run follows.

Contract (SRC-03, removal-only — ids are NEVER renumbered per D-12):

- `verify(article_text, registry)` returns the audit: which occurrences
  resolve to registry rows, which do not, and the counts;
- `strip_invalid_citations(article_text, registry)` removes ONLY the
  offending `[Sx]` token occurrences (the sentence text around them
  stays verbatim) and returns the corrected text plus one deterministic
  pt-BR warning line per removed occurrence;
- `rebuild_references(article_text, registry)` regenerates the references
  section exclusively from registry entries — URLs the run's search/
  registry path actually returned (impossible-by-construction for
  anything else, T-02-01) — in first-registration order with their
  S-ids and titles. Running it REPLACES any previously written
  references block rather than appending a twin.

The registry owns truth: a `[Sx]` is valid exactly when the registry
holds a row with that id (D-12). The registry only ever contains
registered search results, so a URL the run did not return cannot appear
in the rebuilt references.

Row format matches `services.article` byte-for-byte (the same locked
literal) so the verify stage leaves a well-formed assembled article
unchanged — `rebuild_references(assembly_output)` is a byte-identical
passthrough, pinned by tests.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from services.article import R_NO_SOURCES, R_REFERENCES_HEADING

# The [Sx] citation token pattern (SRC-03; the same shape the writer
# strips against section notes — one canonical scanner for the body).
CITE_RE = re.compile(r"\[(S\d+)\]")

# Deterministic pt-BR product string: one warning line per removed
# occurrence (T-02-04: every removal is observable in the artifact).
R_CITATION_REMOVED = (
    "citação inválida removida (id fora do registro desta execução): {sid}"
)


@dataclass(frozen=True)
class CitationAudit:
    """What `verify` found in one article pass (SRC-03).

    `valid_occurrences` and `invalid_occurrences` keep EVERY occurrence in
    order of appearance (repeats included) so counts and warning lines map
    1:1 to what a reader sees in the article.
    """

    valid_occurrences: tuple[str, ...]
    invalid_occurrences: tuple[str, ...]

    @property
    def total_occurrences(self) -> int:
        return len(self.valid_occurrences) + len(self.invalid_occurrences)

    @property
    def valid_count(self) -> int:
        return len(self.valid_occurrences)

    @property
    def invalid_count(self) -> int:
        return len(self.invalid_occurrences)

    @property
    def distinct_valid_ids(self) -> tuple[str, ...]:
        """Distinct valid ids in first-appearance order."""
        seen: list[str] = []
        for sid in self.valid_occurrences:
            if sid not in seen:
                seen.append(sid)
        return tuple(seen)


@dataclass(frozen=True)
class StripResult:
    """Outcome of one removal pass: corrected text + the removal list +
    one pt-BR warning line per removed occurrence (D-10/T-02-04)."""

    text: str
    removed: tuple[str, ...]
    warnings: tuple[str, ...]


def _registry_ids(registry) -> set[str]:
    """The valid-id whitelist: exactly the registry's row ids (D-12)."""
    if registry is None:
        return set()
    return {source.id for source in registry.list()}


def verify(article_text: str, registry) -> CitationAudit:
    """Audit every `[Sx]` token against the registry (pure code, no LLM).

    Returns the ordered occurrence split — valid (registry rows exist)
    vs invalid — from which all counts derive. Never mutates anything.
    """
    valid_ids = _registry_ids(registry)
    valid: list[str] = []
    invalid: list[str] = []
    for match in CITE_RE.finditer(str(article_text)):
        sid = match.group(1)
        (valid if sid in valid_ids else invalid).append(sid)
    return CitationAudit(
        valid_occurrences=tuple(valid), invalid_occurrences=tuple(invalid)
    )


def strip_invalid_citations(article_text: str, registry) -> StripResult:
    """Remove ONLY the offending `[Sx]` occurrences; keep everything else.

    The sentence text around a removed token stays verbatim (removal is
    token-level, never sentence-level); ids are never renumbered. Returns
    the corrected text, the ordered removal list, and one deterministic
    pt-BR warning line per removed occurrence.
    """
    valid_ids = _registry_ids(registry)
    removed: list[str] = []
    warnings: list[str] = []

    def _sub(match: re.Match) -> str:
        sid = match.group(1)
        if sid in valid_ids:
            return match.group(0)
        removed.append(sid)
        warnings.append(R_CITATION_REMOVED.format(sid=sid))
        return ""

    corrected = CITE_RE.sub(_sub, str(article_text))
    return StripResult(
        text=corrected, removed=tuple(removed), warnings=tuple(warnings)
    )


def _reference_rows(registry) -> list[str]:
    """One markdown line per registry row, first-registration order:
    S-id + title (or the URL when the title is blank) + the URL EXACTLY
    as returned. Byte-identical to `services.article`'s rows (the locked
    literal both modules share through the same format)."""
    sources = registry.list() if registry is not None else []
    if not sources:
        return [R_NO_SOURCES]
    return [
        f"- [{source.id}] {source.title.strip() or source.url} — {source.url}"
        for source in sources
    ]


def rebuild_references(article_text: str, registry) -> str:
    """Rebuild the references section from registry rows; replace, never twin.

    The new block is exactly the `## Referências` heading plus one row per
    registry entry in first-registration order (titles included). When the
    article already carries a references section — wherever it sits — the
    LAST heading and everything after it are replaced wholesale; when it
    carries none, the block is appended at the end. Either way the result
    holds EXACTLY ONE references section built only from URLs the run
    actually returned (SRC-03, T-02-01).
    """
    block = "\n".join([R_REFERENCES_HEADING, *_reference_rows(registry)]) + "\n"
    text = str(article_text)
    head, sep, _tail = text.rpartition(R_REFERENCES_HEADING)
    if not sep:
        if not text.strip():
            return block
        return text.rstrip() + "\n\n" + block
    prefix = head.rstrip("\n")
    return (prefix + "\n\n" if prefix else "") + block
