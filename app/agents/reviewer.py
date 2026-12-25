"""ReviewerAgent — per-section emit_review + the deterministic stop gate.

PIPE-05/D-06: after each research round the reviewer makes ONE forced
`emit_review` call whose payload validates against `EmitReview` — every
criterion carries a strictly-bool `met` with a reason (booleans-with-
reasons, D-06 — the Phase-4 per-step one-line causes). The reviewer judges
from the notes gathered so far; the plan's criteria and subquestions are
the measuring stick.

The STOP decision is DETERMINISTIC CODE, never the LLM (T-02-02: a
malformed review payload can never fake an "all criteria met" stop):

    continue while ANY criterion is unmet
                  AND rounds < MAX_ROUNDS (settings, default 3)
                  AND the cumulative researcher-round duration stays
                      under HARD_TIMEOUT (settings, default 300 s);

Coverage (plan 02-07, T-02-02): the met branch is COVERAGE-AWARE. It fires
only for a validated review whose reviewed-section set EQUALS the plan
outline's planned titles — the gate rejects both an under-coverage review
(a planned section silently unreviewed) and reviewer-invented section
titles (>= planned is not enough: invented sections must not ride a met
stop). An evaporated payload (`{"sections": []}` / zero-criteria item)
fails at the EmitReview schema before the gate ever sees it; a degraded/
`None` review never satisfies met either — the loop keeps running under
the same deterministic budgets until a real stop fires.

`evaluate_stop` is the pure gate; the runner's rounds loop consults it
after every reviewer call and records the terminal reason as a trace
event (T-02-04) and on RunContext.

The loop machinery itself is BaseAgent.run_emit_loop (D-07/§9.3): tools
re-sent on every request, verbatim assistant re-attach, max-2 tool-message
errors, the terminating tool_choice="none" call, and the text-JSON
fallback through the plan-01 repair ladder (LLM-07) when
USE_TOOL_CALLING=false. Cache purity across the loop follows
`settle_loop_cache` (D-09).

When `include_images` is enabled and the registry has images on cited
sources, the reviewer attaches bounded multimodal previews (base64 image
parts, SSRF-gated downloads) so it can judge visual evidence. Images the
reviewer lists in `rejected_images` are removed from the registry.
"""

from __future__ import annotations

import json
import time

from pydantic import ValidationError

from app.agents.base import BaseAgent, R_TOOL_ARGS
from app.models.schemas import EmitReview, tool_function
from core.repair import salvage
from services.images import collect_review_images

# Deterministic pt-BR product strings (fail-closed convention, test-locked).
_R_TOOL_UNKNOWN = "ferramenta desconhecida para a revisão: {name} — ferramenta: emit_review"
_R_REVIEW_PARTIAL = "revisão indisponível após reparo — decisão segue sem revisão validada"
_R_IMAGE_REJECTED = "imagem rejeitada pelo revisor (sem relação com a fonte): {url}"

# Terminal stop reasons — the deterministic gate's vocabulary (PIPE-05/D-06;
# recorded as trace events + RunContext.stop_reason, T-02-04).
R_STOP_MET = "critérios de sucesso atendidos — pesquisa concluída"
R_STOP_MAX_ROUNDS = "limite de rodadas atingido (MAX_ROUNDS={limit})"
R_STOP_TIMEOUT = "tempo limite da fase de rodadas atingido (HARD_TIMEOUT)"

_EMIT_TOOL_CHOICE = {"type": "function", "function": {"name": "emit_review"}}

EMIT_REVIEW_TOOL = tool_function(
    "emit_review",
    "Emita a revisão por seção: critérios com met e reason, além das "
    "subperguntas ainda abertas.",
    EmitReview,
)


def evaluate_stop(
    review: EmitReview | None,
    *,
    round_index: int,
    max_rounds: int,
    rounds_ms: int,
    hard_timeout_ms: int,
    planned_sections: frozenset[str] | None = None,
) -> tuple[bool, str]:
    """The deterministic stop gate (PIPE-05/D-06) — pure code, never the LLM.

    Order of the branches: met first (a satisfied plan stops at ANY round),
    then the round budget, then the time budget.

    The met branch is coverage-aware (plan 02-07, T-02-02): a review
    satisfies the plan only when it names at least one section, every
    reviewed criterion is met, AND — when `planned_sections` is provided
    (the plan outline's title set) — the reviewed section set EQUALS it.
    Equality is deliberate: a review covering fewer planned titles is
    under-coverage (a planned section was silently unreviewed) and a
    review with an invented extra title rides no met stop either. A
    `None` review (degraded — a refused/evaporated payload fails at the
    EmitReview schema and degrades) NEVER satisfies met under any budget;
    the loop keeps running until a real stop branch fires.
    """
    if review is not None and bool(review.sections) and (
        planned_sections is None
        or {item.section for item in review.sections} == planned_sections
    ) and all(
        criterion.met
        for item in review.sections
        for criterion in item.criteria
    ):
        return True, R_STOP_MET
    if round_index >= max_rounds:
        return True, R_STOP_MAX_ROUNDS.format(limit=max_rounds)
    if rounds_ms >= hard_timeout_ms:
        return True, R_STOP_TIMEOUT
    return False, ""


class ReviewerAgent(BaseAgent):
    """The review stage: one forced emit_review over the notes so far."""

    tools = [EMIT_REVIEW_TOOL]

    def __init__(
        self,
        *,
        stage: str,
        settings,
        llm,
        trace,
        cache=None,
        plan=None,
        known_notes: list[dict] | None = None,
        round_index: int = 1,
        style_preset: str = "blog",
        registry=None,
        include_images: bool | None = None,
        image_loader=None,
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
        if stage != "review":
            raise ValueError(
                f"ReviewerAgent atende apenas o estágio 'review' (recebido {stage!r})"
            )
        self.plan = plan
        self.known_notes = list(known_notes or [])
        self.round_index = int(round_index)
        self.style_preset = style_preset
        self.registry = registry
        self.include_images = (
            bool(include_images)
            if include_images is not None
            else bool(getattr(settings, "include_images", True))
        )
        self.image_loader = image_loader

    @staticmethod
    def _load_prompt(stage: str) -> str:
        """D-18: the review stage's prompt file is `review.md`."""
        if stage != "review":
            raise ValueError(
                f"ReviewerAgent atende apenas o estágio 'review' (recebido {stage!r})"
            )
        return BaseAgent._load_prompt("review")

    # ---------- the review call (PIPE-05) ----------

    def run_review(self) -> EmitReview | None:
        """One forced emit_review over the notes so far; returns the
        validated review or None (degraded — the stop gate treats None as
        not-met and the rounds budget decides; never a faked stop)."""
        started = time.perf_counter()
        images, image_warnings = collect_review_images(
            self.known_notes,
            self.registry,
            include_images=self.include_images,
            loader=self.image_loader,
        )
        prompt = self.render(
            self.template,
            {
                "outline": self._outline_text(),
                "criteria": self._criteria_text(),
                "known_notes": json.dumps(self.known_notes, ensure_ascii=False, indent=2),
                "style_preset": self.style_preset,
                "output_language": self.output_language,
            },
        )
        messages = self._review_messages(prompt, images)
        outcome, review, validated = self.run_emit_loop(
            messages,
            use_tools=bool(self.settings.use_tool_calling),
            forced_choice=_EMIT_TOOL_CHOICE,
            dispatch=self._dispatch_tool_calls,
            extract=self._extract_from_text,
        )
        warnings = list(image_warnings) + list(outcome.warnings)
        if review is not None and images and self.registry is not None:
            attached = {image["url"] for image in images}
            rejected = {
                str(url).strip()
                for url in review.rejected_images
                if str(url).strip() in attached
            }
            if rejected:
                self.registry.reject_images(rejected)
                warnings.extend(
                    _R_IMAGE_REJECTED.format(url=url) for url in sorted(rejected)
                )
        if review is None:
            warnings.append(_R_REVIEW_PARTIAL)
        self.settle_loop_cache(outcome.pending, validated)
        duration_ms = max(int((time.perf_counter() - started) * 1000), 0)
        self.trace.emit(
            self.stage,
            self.model,
            calls=outcome.calls,
            est_tokens=self._estimate_tokens(prompt, outcome.response),
            duration_ms=duration_ms,
            warning="; ".join(warnings) if warnings else None,
        )
        return review

    def _review_messages(self, prompt: str, images: list[dict]) -> list[dict]:
        """User message with optional multimodal image parts.

        Without images the message stays the plain string shape. With images
        the text prompt is the first part, followed by one labelled text part
        and one `image_url` part per attached source image (base64 data URL).
        """
        messages = self.build_messages(prompt)
        if not images:
            return messages
        parts: list[dict] = [{"type": "text", "text": prompt}]
        for image in images:
            caption = str(image.get("caption") or "").strip() or "(sem legenda)"
            label = (
                f"Attached image — fonte {image['source_id']} ({caption}) — "
                f"URL: {image['url']}"
            )
            parts.append({"type": "text", "text": label})
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": image["data_url"]},
                }
            )
        messages[0]["content"] = parts
        return messages

    # ---------- the tool dispatch (D-07: clear errors, max 2 replies) ----------

    def _dispatch_tool_calls(
        self, tool_calls: list[dict], messages: list[dict]
    ) -> EmitReview | None:
        """Validate each tool call; emit_review validates → terminal payload.
        Anything else (invalid args, nonexistent tool) is answered with a
        clear tool-message error under the max-2-tries budget — the loop
        NEVER breaks on them."""
        for call in tool_calls:
            name, raw = self._tool_identity(call)
            if name == "emit_review":
                payload, detail = self._parse_arguments(raw)
                if payload is None or not isinstance(payload, dict):
                    self.tool_error_reply(
                        call, messages,
                        R_TOOL_ARGS.format(name="emit_review", detail=detail or "payload ausente"),
                    )
                    continue
                try:
                    return EmitReview.model_validate(payload)
                except ValidationError as error:
                    self.tool_error_reply(
                        call, messages,
                        R_TOOL_ARGS.format(name="emit_review", detail=error.errors()[0]["msg"]),
                    )
                    continue
            self.tool_error_reply(call, messages, _R_TOOL_UNKNOWN.format(name=name))
        return None

    # ---------- text-JSON fallback (LLM-07 via the repair ladder) ----------

    def _extract_from_text(self, content: str) -> tuple[EmitReview | None, str]:
        payload, warning = salvage(content)
        if isinstance(payload, dict):
            try:
                return EmitReview.model_validate(payload), ""
            except ValidationError:
                return None, warning
        return None, warning

    # ---------- prompt inputs (D-17/D-18 tokens) ----------

    def _outline_text(self) -> str:
        if self.plan is None:
            return "(sem esboço — revisão segue sem planejamento)"
        return json.dumps(self.plan.outline.model_dump(), ensure_ascii=False, indent=2)

    def _criteria_text(self) -> str:
        if self.plan is None:
            return "[]"
        return json.dumps(self.plan.success_criteria, ensure_ascii=False, indent=2)
