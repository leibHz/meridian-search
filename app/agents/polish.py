"""PolishAgent — the pipeline's final LLM stage (PIPE-06, plan 02-05 Task 3).

Polish runs across the ASSEMBLED draft — every written chapter at once —
through exactly TWO chained calls (the budget map houses exactly 2 polish
calls; the arithmetic pin in tests/test_budget.py already counted them):

1. the DEDUPE pass: one call over the concatenated draft chapters that
   removes repetition/duplication across sections and returns the whole
   polished draft;
2. the SUMMARY pass: one call over the polished draft that produces the
   executive summary paragraph placed at the top of article.md as the
   lead block (styled rendering is Phase 3's REPT-05 concern — here it is
   plain markdown text).

Both passes are real LLM calls, never string hacks (PIPE-06): the model
decides what reads as repetition; code only validates, degrades, and
records. The loaded style preset's BODY rides both prompts through
`{style_preset}` (PIPE-08/D-16) — the style shapes the polish voice
exactly as it shaped the writer's.

`{polish_task}` (a stage-local D-18 token beside the plan-mandated
{draft_sections}/{style_preset}/{briefing}) carries the per-call task
instruction. It is load-bearing, not cosmetic: the two passes share every
other input, so without a varying token the dedupe and summary requests
would collide on the SAME D-09 cache key and the second call would
re-serve the deduped draft as its own "summary" — the task token keeps
the two calls two calls (and the budget map honest: 2 charged calls).

Citation posture (SRC-03 formatting slice): the prompt PRESERVES [Sx]
verbatim (never renumber, never invent ids/URLs) and the agent performs
NO citation filtering — the body's ids map to registry sources and the
deterministic code verifier lands in plan 06 (defense in depth across
plans; the writer already stripped cross-section leaks per section).

Cache purity (D-09): each pass's row is confirmed only when the response
carries non-empty prose (the polish validation, mirroring the writer);
empty responses drop the row. Cache hits re-serve the same raw prose.

Partial-result posture (D-10): an empty dedupe response degrades to the
raw draft (chapters stay; pt-BR warning recorded); an empty summary
response degrades to a deterministic pt-BR lead line + warning — the
run never crashes and the assembly always has a body to build on. The
typed BudgetExhausted from the chain propagates untouched: the runner
catches it at the stage boundary, and whatever polish produced so far
(potentially nothing) flows into the article assembly as the best
partial.
"""

from __future__ import annotations

import json
import time

from app.agents.base import BaseAgent, llm_payload
from services.presets import load_style

# Deterministic pt-BR product strings (fail-closed convention, test-locked).
R_TASK_DEDUPE = (
    "Remover repetições: devolva o rascunho COMPLETO em markdown, "
    "preservando o cabeçalho ## de cada seção e removendo os blocos "
    "duplicados ou redundantes entre seções — sem adicionar conteúdo novo."
)
R_TASK_SUMMARY = (
    "Resumo executivo: devolva UM parágrafo em português (no máximo 5 "
    "frases) que sintetize o relatório inteiro para quem só lerá o topo — "
    "apenas o parágrafo, sem cabeçalho."
)
R_POLISH_EMPTY_RESPONSE = (
    "resposta vazia do modelo no polimento — rascunho original mantido"
)
R_SUMMARY_EMPTY_RESPONSE = (
    "resposta vazia do modelo no resumo — resumo executivo substituído por aviso determinístico"
)
R_SUMMARY_FALLBACK = "(Resumo executivo indisponível nesta execução parcial.)"


class PolishAgent(BaseAgent):
    """The polish stage: dedupe the assembled draft, then summarize it."""

    def __init__(
        self,
        *,
        stage: str,
        settings,
        llm,
        trace,
        cache=None,
        briefing=None,
        topic: str = "",
        sections: list[str] | None = None,
        style_preset: str = "blog",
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
        if stage != "polish":
            raise ValueError(
                f"PolishAgent atende apenas o estágio 'polish' (recebido {stage!r})"
            )
        # PIPE-08/D-16: the preset loads (and validates) HERE — an unknown
        # style name fails closed with the typed pt-BR error before any
        # call is made; the BODY is the text injected into both prompts.
        self.preset = load_style(style_preset)
        self.briefing = briefing
        self.topic = topic
        self.sections = list(sections or [])
        # Results (consumed by services/article.py through the runner):
        self.polished_sections: str = ""
        self.executive_summary: str = ""

    @staticmethod
    def _load_prompt(stage: str) -> str:
        """D-18: one file per stage — the polish stage's prompt is polish.md."""
        if stage != "polish":
            raise ValueError(
                f"PolishAgent atende apenas o estágio 'polish' (recebido {stage!r})"
            )
        return BaseAgent._load_prompt("polish")

    # ---------- the two passes (PIPE-06: exec summary + dedup) ----------

    def run(self) -> tuple[str, str]:
        """Run the two polish passes; return (polished_sections, exec_summary).

        The typed BudgetExhausted from the chain propagates — whatever this
        agent produced before the wall stays behind as the best partial;
        the runner's stage boundary catch records the cap warning and the
        assembly proceeds on the state that survived.
        """
        draft = "\n\n".join(self.sections)
        self.polished_sections = self._polish_pass(R_TASK_DEDUPE, draft, empty_draft=False)
        self.executive_summary = self._polish_pass(
            R_TASK_SUMMARY, self.polished_sections, empty_draft=True
        )
        return self.polished_sections, self.executive_summary

    def _polish_pass(
        self, task: str, draft_sections: str, *, empty_draft: bool
    ) -> str:
        """ONE chained call for one polish pass + ONE trace event.

        `empty_draft` selects the degradation when the model answers
        nothing: the dedupe pass keeps the draft it was handed; the summary
        pass falls back to the deterministic pt-BR lead line.
        """
        started = time.perf_counter()
        warnings: list[str] = []
        prompt = self.render(
            self.template,
            {
                "polish_task": task,
                "style_preset": self.preset.body,
                "briefing": self._briefing_text(),
                "draft_sections": draft_sections,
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
                # non-empty prose IS the pass's validation: promote the row
                # so future identical requests re-serve it zero-charge.
                self.cache.confirm(key, llm_payload(response))
            result = content
        else:
            if self.cache is not None:
                self.cache.drop(key)  # empty payload: never serves (SC4)
            warnings.append(
                R_POLISH_EMPTY_RESPONSE if not empty_draft else R_SUMMARY_EMPTY_RESPONSE
            )
            result = draft_sections if not empty_draft else R_SUMMARY_FALLBACK
        duration_ms = max(int((time.perf_counter() - started) * 1000), 0)
        self.trace.emit(
            self.stage,
            self.model,
            calls=1,
            est_tokens=self._estimate_tokens(prompt, response),
            duration_ms=duration_ms,
            warning="; ".join(warnings) if warnings else None,
        )
        return result

    # ---------- prompt inputs (D-17/D-18 tokens) ----------

    def _briefing_text(self) -> str:
        if self.briefing is None:
            if self.topic:
                return f"(briefing indisponível — tema da pesquisa: {self.topic})"
            return "(briefing indisponível — execução parcial)"
        return json.dumps(self.briefing.model_dump(), ensure_ascii=False, indent=2)
