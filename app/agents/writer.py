"""WriterAgent — section-by-section writing (PIPE-06, plan 02-05).

The pipeline's product surface: every planned section becomes ONE plain
markdown chapter produced by ONE chained call, written USING ONLY that
section's notes (PIPE-06):

- the section ↔ sub-question mapping is the notes filter: a section's
  notes are exactly the accumulated round notes whose `sub_question`
  answers one of that section's `subquestions` — exact membership first,
  then a conservative normalized-similarity fallback (live models may
  paraphrase); the cap itself was enforced upstream at the planner —
  plan.json is the single capped authority;
- the loaded style preset's BODY (D-16, `services/presets.load_style`)
  rides the prompt through `{style_preset}` (PIPE-08) — the style
  materially shapes the writing voice;
- the section's criteria (D-06) come from the LAST validated review
  when it covers the section, else from the plan's global success
  criteria — the writer is guided by the measuring stick either way;
- output is PLAIN PROSE markdown (no emit_* schema is invented here:
  structured schemas are mandated only for plan/notes/review per D-04),
  beginning with the section's `##` heading so chapters concatenate
  into the article draft;

Citation discipline (SRC-03 formatting posture — the code verifier
itself lands in plan 06, defense in depth across plans):

- the prompt forbids [Sx] beyond the section's known ids (T-02-02);
- the agent ALSO enforces it in code: any `[Sx]` in the response whose
  id is NOT among the section notes' source ids is STRIPPED with the
  deterministic pt-BR warning (cross-section leakage never survives);
  ids are never renumbered, nothing is invented — removal only;

Partial-result posture (D-10): an empty-notes section still gets its
ONE call and produces the section shell with the pt-BR irrelevance
warning (never skipped silently); an empty model response degrades to a
deterministic shell chapter + warning; the typed BudgetExhausted from
the chain propagates untouched — the runner catches it at the stage
boundary, and chapters already written stay persisted (best partial).

Cache purity (D-09): each call's row is confirmed only when the
response carries non-empty prose (the writer's validation); empty
responses drop the row. Cache hits re-serve the same raw prose and the
citation filter re-applies deterministically — post-processing lives at
the agent layer, never inside the cache.

Draft persistence: chapters accumulate in `self.sections` and
`article.md` inside the run folder is REWRITTEN from that state after
every section (appendable + idempotent — same state, same bytes; the
final article assembly with title/summary/references is plan 02-05
Task 3's `services/article.py`, which overwrites this draft).
"""

from __future__ import annotations

import difflib
import json
import os
import re
import time
import unicodedata

from app.agents.base import BaseAgent, llm_payload
from app.models.schemas import EmitPlan
from services.presets import load_style

# Deterministic pt-BR product strings (fail-closed convention, test-locked).
R_SECTION_EMPTY_NOTES = (
    "seção sem notas reunidas — cobertura ausente ou subpergunta não respondida"
)
R_CITATION_STRIPPED = "citação removida (fonte fora das notas da seção): {sid}"
R_SECTION_EMPTY_RESPONSE = (
    "resposta vazia do modelo — capítulo substituído por aviso determinístico"
)
R_PLAN_MISSING = "plano ausente — nenhuma seção para escrever"

# The [Sx] citation scanner (SRC-03 shape; removal-only, never renumber).
CITE_RE = re.compile(r"\[(S\d+)\]")


def filter_citations(text: str, valid_ids: set[str]) -> tuple[str, list[str]]:
    """Strip every `[Sx]` whose id is not in `valid_ids`; return the cleaned
    text plus the removed ids in order of appearance (removal only — the
    surrounding prose is preserved verbatim)."""
    removed: list[str] = []

    def _sub(match: re.Match) -> str:
        if match.group(1) in valid_ids:
            return match.group(0)
        removed.append(match.group(1))
        return ""

    return CITE_RE.sub(_sub, text), removed


# Tolerant sub_question ↔ section matching (live robustness): real models
# occasionally paraphrase or fold case/accents into the `sub_question` they
# emit. The PIPE-03 → PIPE-06 contract (a section's notes are the notes that
# answer THAT section's subquestions) is preserved by exact membership FIRST
# and a conservative normalized-similarity fallback SECOND — plan CRITERIA
# (global, not per-section) never clear the similarity floor, so they stay
# excluded by design.
_FOLD_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_NOTE_MATCH_RATIO = 0.75


def _normalize_question(text: str) -> str:
    """Fold case/accents/punctuation and collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _FOLD_PUNCT_RE.sub(" ", stripped.casefold()).strip()


def note_matches_section(sub_question: str, wanted: list[str]) -> bool:
    """One note's `sub_question` against a section's subquestions: exact
    normalized equality or a conservative similarity floor (paraphrase
    rescue); anything looser stays out."""
    norm_sq = _normalize_question(sub_question)
    if not norm_sq:
        return False
    for candidate in wanted:
        norm_c = _normalize_question(candidate)
        if norm_sq == norm_c:
            return True
        if difflib.SequenceMatcher(None, norm_sq, norm_c).ratio() >= _NOTE_MATCH_RATIO:
            return True
    return False


class WriterAgent(BaseAgent):
    """The write stage: one call per planned section, its own notes only."""

    def __init__(
        self,
        *,
        stage: str,
        settings,
        llm,
        trace,
        cache=None,
        plan: EmitPlan | None = None,
        briefing=None,
        topic: str = "",
        review=None,
        notes: list[dict] | None = None,
        style_preset: str = "blog",
        artifacts_dir=None,
        parallel_tool_calls: bool = True,
    ) -> None:
        super().__init__(
            stage=stage,
            settings=settings,
            llm=llm,
            trace=trace,
            cache=cache,
            parallel_tool_calls=parallel_tool_calls,
        )
        if stage != "write":
            raise ValueError(
                f"WriterAgent atende apenas o estágio 'write' (recebido {stage!r})"
            )
        # PIPE-08/D-16: the preset loads (and validates) HERE — an unknown
        # style name fails closed with the typed pt-BR error before any
        # call is made; the BODY is the text injected into the prompt.
        self.preset = load_style(style_preset)
        self.plan = plan
        self.briefing = briefing
        self.topic = topic
        self.review = review
        self.notes = list(notes or [])
        self.artifacts_dir = artifacts_dir
        self.sections: list[str] = []

    @staticmethod
    def _load_prompt(stage: str) -> str:
        """D-18: one file per stage — the write stage's prompt is writer.md."""
        if stage != "write":
            raise ValueError(
                f"WriterAgent atende apenas o estágio 'write' (recebido {stage!r})"
            )
        return BaseAgent._load_prompt("writer")

    # ---------- the section loop (PIPE-06) ----------

    def run(self) -> list[str]:
        """Write every planned section in order, ONE call each.

        Returns the accumulated chapter list. The typed BudgetExhausted
        from the chain propagates — chapters already written (and their
        trace events) stay behind as the best partial; the runner's stage
        boundary catch records the cap warning.
        """
        if self.plan is None:
            self.trace.emit(
                self.stage, self.model, calls=0, est_tokens=0, duration_ms=0,
                warning=R_PLAN_MISSING,
            )
            return self.sections
        for section in self.plan.outline.sections:
            self._write_section(section)
        return self.sections

    def _write_section(self, section) -> None:
        """One section: filter notes → render → ONE chained call → validate
        → citation-filter → append + persist draft → ONE trace event
        (write events per call, plan 02-05)."""
        started = time.perf_counter()
        notes = self._section_notes(section)
        warnings: list[str] = []
        if not notes:
            warnings.append(R_SECTION_EMPTY_NOTES)
        prompt = self.render(
            self.template,
            {
                "briefing": self._briefing_text(),
                "outline": self._outline_text(),
                "section_criteria": self._section_criteria_text(section),
                "section_notes": (
                    json.dumps(notes, ensure_ascii=False, indent=2)
                    if notes
                    else "(nenhuma nota reunida para esta seção)"
                ),
                "style_preset": self.preset.body,
                "output_language": self.output_language,
            },
        )
        messages = self.build_messages(prompt)
        key = self.request_key(messages)  # the EXACT chain key (D-09)
        response = self.llm.chat(
            messages,
            tools=None,
            tool_choice=None,
            reasoning=self.reasoning,
            parallel_tool_calls=self.parallel_tool_calls,
        )
        content = (response.content or "").strip()
        if content:
            if self.cache is not None:
                # non-empty prose IS the writer's validation: promote the
                # row so future identical requests re-serve it zero-charge.
                self.cache.confirm(key, llm_payload(response))
            text, removed = self._filter_section_citations(content, notes)
            for sid in removed:
                warnings.append(R_CITATION_STRIPPED.format(sid=sid))
        else:
            if self.cache is not None:
                self.cache.drop(key)  # empty payload: never serves (SC4)
            warnings.append(R_SECTION_EMPTY_RESPONSE)
            text = (
                f"## {section.title}\n\n"
                "(Seção sem conteúdo — a resposta do modelo veio vazia.)"
            )
        self.sections.append(text)
        self._persist_draft()
        duration_ms = max(int((time.perf_counter() - started) * 1000), 0)
        self.trace.emit(
            self.stage,
            self.model,
            calls=1,
            est_tokens=self._estimate_tokens(prompt, response),
            duration_ms=duration_ms,
            warning="; ".join(warnings) if warnings else None,
        )

    # ---------- the section ↔ sub-question mapping (PIPE-03 → PIPE-06) ----------

    def _section_notes(self, section) -> list[dict]:
        """THE SECTION'S OWN notes: accumulated round notes whose
        `sub_question` answers one of this section's planned subquestions —
        exact membership first (the deterministic contract), then the conservative
        normalized-similarity fallback (live-model paraphrase rescue)."""
        wanted = list(section.subquestions)
        exact = set(wanted)
        return [
            note for note in self.notes
            if str(note.get("sub_question") or "") in exact
            or note_matches_section(str(note.get("sub_question") or ""), wanted)
        ]

    @staticmethod
    def _filter_section_citations(text: str, notes: list[dict]) -> tuple[str, list[str]]:
        """Strip citations outside the section notes' ids (T-02-02 writer-side
        mitigation; the plan-06 registry verifier is the deterministic
        backstop)."""
        valid = {str(note.get("source_id") or "") for note in notes}
        return filter_citations(text, valid)

    # ---------- prompt inputs (D-17/D-18 tokens) ----------

    def _briefing_text(self) -> str:
        if self.briefing is None:
            return "(briefing indisponível — degrade para o tema)"
        return json.dumps(self.briefing.model_dump(), ensure_ascii=False, indent=2)

    def _outline_text(self) -> str:
        if self.plan is None:
            return "(sem esboço — escrita segue sem planejamento)"
        return json.dumps(self.plan.outline.model_dump(), ensure_ascii=False, indent=2)

    def _section_criteria_text(self, section) -> str:
        """The section's measuring stick (D-06): the LAST validated review's
        per-section criteria when it covers this section, else the plan's
        global success criteria. The block names the section so the model
        knows which chapter to write (the title is part of the criteria
        context, not a separate prompt token)."""
        lines = [f"Seção a escrever: {section.title}"]
        if self.review is not None:
            for item in self.review.sections:
                if item.section != section.title:
                    continue
                for criterion in item.criteria:
                    state = "atendido" if criterion.met else "pendente"
                    lines.append(f"- {criterion.criterion} ({state}): {criterion.reason}")
                if item.open_subquestions:
                    lines.append(
                        "Subperguntas ainda abertas: " + "; ".join(item.open_subquestions)
                    )
                if len(lines) == 1:
                    lines.append("(revisão sem critérios para esta seção)")
                return "\n".join(lines)
        if self.plan is not None and self.plan.success_criteria:
            lines.extend(f"- {criterion}" for criterion in self.plan.success_criteria)
            return "\n".join(lines)
        lines.append("(sem critérios — plano parcial)")
        return "\n".join(lines)

    # ---------- draft persistence (appendable + idempotent) ----------

    @property
    def draft_path(self):
        """The article.md draft path inside the run folder (None without a dir)."""
        if self.artifacts_dir is None:
            return None
        from pathlib import Path

        return Path(self.artifacts_dir) / "article.md"

    def _persist_draft(self) -> None:
        """Rewrite article.md from the accumulated state (atomic temp+replace).

        Idempotent by construction: persisting the same section list twice
        yields identical bytes — the file always mirrors the state, never
        blind-appends (the final assembly in Task 3 overwrites this draft
        with the titled/summarized/referenced deliverable)."""
        path = self.draft_path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = "\n\n".join(self.sections) + "\n" if self.sections else ""
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)
