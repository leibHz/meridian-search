"""Planner agent — the forced emit_plan stage (PIPE-03, LLM-07/D-07/D-10).

Consumes the briefing + the interview perspective notes from RunContext and
emits the plan through the FORCED tool path: `tools = [emit_plan]` with
`tool_choice` = the function itself; the payload validates against the
plan-01 `EmitPlan` schema (objective + success criteria + hierarchical
outline with per-section subquestions).

D-07 semantics at this stage's single-call scale (the general loop
machinery is plan 04's):
- tools re-sent on EVERY request (even the terminating "none" call);
- the assistant message is re-attached verbatim (tool_calls +
  reasoning_details untouched);
- invalid tool arguments and nonexistent tool names are answered with a
  clear tool-role error message under the max-2-tries budget — the loop
  NEVER breaks on them;
- the loop terminates by validation success or by the step budget
  (`settings.max_tool_steps`), and the BUDGET's last act is the final
  `tool_choice="none"` call - the drill test proves the survival;
- `USE_TOOL_CALLING=false` switches the same stage to text-JSON prompting
  through the plan-01 repair ladder (`core.repair.salvage`), and the trace
  event records the fallback (LLM-07);
- empty/failed extraction after repair degrades to the BEST-PARTIAL plan
  (objective from the briefing/topic, one schema-valid section, empty
  criteria) with the deterministic pt-BR warning on the trace event (D-10
  posture: never crash, always an artifact).

D-01's third knob is consumed HERE at the section-production seam:
`max_sections` (None = all) truncates the outline to that many sections in
emitted order — deterministic — so plan.json is the single capped
authority downstream consumers read (the reviewer's per-section criteria
and the writer's one-call-per-section loop both inherit the cap without
re-checking it).

Cache purity (D-09) across the multi-call loop: every chained call writes
its PENDING row; the agent layer confirms ONLY the row whose payload
validated (LLM-shape codec, same key recomputation as the chain) and
drops every other row — an unvalidated payload never serves.
"""

from __future__ import annotations

import json
import time

from pydantic import ValidationError

from app.agents.base import BaseAgent
from app.models.schemas import EmitPlan, Outline, OutlineSection, tool_function
from core.repair import salvage

# Deterministic pt-BR product strings (fail-closed convention, test-locked).
_R_TOOL_UNKNOWN = (
    "ferramenta desconhecida para este estágio: {name} — ferramentas disponíveis: emit_plan"
)
_R_TOOL_ARGS = "argumentos inválidos para emit_plan: {detail}"
_R_PLAN_PARTIAL = "plano inválido após reparo — melhor plano parcial mantido"
_R_PLAN_FALLBACK = (
    "USE_TOOL_CALLING=false: extração por JSON textual via escada de reparo"
)
_MAX_TOOL_ERROR_REPLIES = 2  # D-07: at most 2 tool-message error replies

EMIT_PLAN_TOOL = tool_function(
    "emit_plan",
    "Emita o plano da pesquisa: objetivo, critérios de sucesso por seção e "
    "esboço hierárquico com subperguntas por seção.",
    EmitPlan,
)


def _llm_payload(response) -> dict:
    """Response dict in the SAME codec the wrap chain's pending_put uses —
    cache hits normalize back into an identical LLMResponse."""
    return {
        "content": response.content,
        "tool_calls": response.tool_calls,
        "reasoning_details": response.reasoning_details,
        "usage": response.usage,
        "finish_reason": response.finish_reason,
    }


class PlannerAgent(BaseAgent):
    """Plan stage: forced emit_plan → validated/capped plan (never breaks)."""

    tools = [EMIT_PLAN_TOOL]
    tool_choice = {"type": "function", "function": {"name": "emit_plan"}}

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
        perspective_notes: list[dict] | None = None,
        max_sections: int | None = None,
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
        self.briefing = briefing
        self.topic = topic
        self.perspective_notes = list(perspective_notes or [])
        self.max_sections = max_sections
        self.plan: EmitPlan | None = None
        # Loop observability (the D-07 contract, externally assertable):
        self.tool_errors = 0

    # ---------- the forced-emission loop (single-call scale) ----------

    def run(self, bindings: dict[str, str] | None = None) -> EmitPlan:
        """Drive the forced loop; ALWAYS return an EmitPlan (best partial).

        ONE trace event for the whole stage with the TOTAL chained call
        count; the warning field carries the fallback/degradation notes.
        """
        bindings = bindings or {}
        started = time.perf_counter()
        use_tools = bool(self.settings.use_tool_calling)
        warnings: list[str] = []
        if not use_tools:
            warnings.append(_R_PLAN_FALLBACK)
        prompt = self.render(self.template, {
            "briefing": self._briefing_text(),
            "perspective_notes": json.dumps(self.perspective_notes, ensure_ascii=False, indent=2),
            "output_language": self.output_language,
            **bindings,
        })
        messages = self.build_messages(prompt)
        pending: list[tuple[str, dict]] = []  # (key, payload) per chained call
        plan: EmitPlan | None = None
        validated = False
        calls = 0
        steps = 0
        max_steps = max(int(self.settings.max_tool_steps), 1)
        last_response = None

        while plan is None and steps < max_steps:
            request_key = self.request_key(messages)  # the REQUEST key —
            # computed BEFORE the assistant re-attach so it matches the
            # exact chain key the wrap node used for its PENDING row (D-09).
            response = self.llm.chat(
                messages,
                tools=self.tools if use_tools else None,
                tool_choice=self.tool_choice if use_tools else None,
                reasoning=self.reasoning,
                parallel_tool_calls=self.parallel_tool_calls,
            )
            last_response = response
            messages.append(self._verbatim_assistant(response))
            calls += 1
            steps += 1
            pending.append((request_key, _llm_payload(response)))
            if use_tools and response.tool_calls:
                for call in response.tool_calls:
                    candidate = self._handle_tool_call(call, messages)
                    if candidate is not None:
                        plan = candidate
                        validated = True
                        break
            else:
                candidate, warning = self._extract_from_text(response.content or "")
                if warning:
                    warnings.append(warning)
                if candidate is not None:
                    plan = candidate
                    validated = True

        if plan is None:
            # Step budget spent — the terminating "none" call (D-07: the
            # loop NEVER breaks; this call ends it deterministically).
            request_key = self.request_key(messages)  # REQUEST key (see above)
            response = self.llm.chat(
                messages,
                tools=self.tools,
                tool_choice="none",
                reasoning=self.reasoning,
                parallel_tool_calls=self.parallel_tool_calls,
            )
            last_response = response
            messages.append(self._verbatim_assistant(response))
            calls += 1
            pending.append((request_key, _llm_payload(response)))
            candidate, warning = self._extract_from_text(response.content or "")
            if warning:
                warnings.append(warning)
            if candidate is not None:
                plan = candidate
                validated = True

        if plan is None:
            plan = self.best_partial_plan()
            warnings.append(_R_PLAN_PARTIAL)

        plan = self._apply_section_cap(plan)
        self._settle_cache(pending, validated)
        self.plan = plan

        duration_ms = max(int((time.perf_counter() - started) * 1000), 0)
        self.trace.emit(
            self.stage,
            self.model,
            calls=calls,
            est_tokens=self._estimate_tokens(prompt, last_response),
            duration_ms=duration_ms,
            warning="; ".join(warnings) if warnings else None,
        )
        return plan

    # ---------- tool dispatch (D-07: clear errors, max 2 replies) ----------

    def _handle_tool_call(self, call: dict, messages: list[dict]) -> EmitPlan | None:
        """Validate one tool call; unknown/invalid → tool-message error.

        Returns the validated plan on success, None otherwise. The first
        TWO error instances get tool-role replies (max-2-tries); later
        errors are counted but never answered — the loop continues either
        way and only the step budget or a valid emit ends it.
        """
        name, raw_arguments = self._tool_identity(call)
        if name != "emit_plan":
            self.tool_errors += 1
            if self.tool_errors <= _MAX_TOOL_ERROR_REPLIES:
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": _R_TOOL_UNKNOWN.format(name=name),
                })
            return None
        try:
            payload = json.loads(raw_arguments) if raw_arguments else None
        except (TypeError, ValueError) as error:
            payload = None
            detail = f"JSON ilegível ({error})"
        else:
            detail = ""
        if payload is None:
            self.tool_errors += 1
            if self.tool_errors <= _MAX_TOOL_ERROR_REPLIES:
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": _R_TOOL_ARGS.format(detail=detail or "payload ausente"),
                })
            return None
        try:
            return EmitPlan.model_validate(payload)
        except ValidationError as error:
            self.tool_errors += 1
            if self.tool_errors <= _MAX_TOOL_ERROR_REPLIES:
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": _R_TOOL_ARGS.format(detail=error.errors()[0]["msg"]),
                })
            return None

    @staticmethod
    def _tool_identity(call: dict) -> tuple[str, str]:
        """Tolerant identity read (A7): flat {name, arguments} (doubles) or
        nested function{} (OpenAI-compatible wire shape)."""
        function = call.get("function") or {}
        name = call.get("name") or function.get("name") or ""
        arguments = call.get("arguments")
        if arguments is None:
            arguments = function.get("arguments", "")
        return name, arguments if isinstance(arguments, str) else json.dumps(arguments)

    # ---------- text-JSON fallback + degradation ----------

    def _extract_from_text(self, content: str) -> tuple[EmitPlan | None, str]:
        """Repair-ladder extraction → EmitPlan validation; (plan, warning)."""
        payload, warning = salvage(content)
        if isinstance(payload, dict):
            try:
                return EmitPlan.model_validate(payload), ""
            except ValidationError:
                return None, warning
        return None, warning

    def best_partial_plan(self) -> EmitPlan:
        """Deterministic best partial (D-10): objective from the briefing or
        topic, one schema-valid section, empty criteria — nothing invented.

        PUBLIC seam (plan 02-08): this is the fallback the COMPOSITION ROOT
        dereferences when a budget wall trips at the plan stage boundary —
        the pipeline's catch arm calls it so the planner slot is never left
        unset and the partial plan is persisted + echoed exactly like a
        complete one (D-10 never-crash posture).
        """
        objective = self.briefing.objective if self.briefing is not None else self.topic
        return EmitPlan(
            objective=objective or "(sem objetivo)",
            success_criteria=[],
            outline=Outline(sections=[OutlineSection(title=objective or "Pesquisa", subquestions=[])]),
        )

    def _apply_section_cap(self, plan: EmitPlan) -> EmitPlan:
        """D-01's third knob consumed HERE (the section-production seam):
        truncate the outline in emitted order when max_sections is set."""
        if self.max_sections is None:
            return plan
        sections = plan.outline.sections[: max(int(self.max_sections), 0)]
        return plan.model_copy(
            update={"outline": Outline(sections=sections)}
        )

    # ---------- cache purity across the loop (D-09) ----------

    def _settle_cache(self, pending: list[tuple[str, dict]], validated: bool) -> None:
        """Confirm the validated row ONLY when the final payload validated;
        drop every other row (an unvalidated payload never serves, D-09).

        The loop's payloads are LLM-shape codec dicts; the validated plan
        itself is NOT the cached payload (cache hits must normalize back
        into the SAME LLMResponse the agent validated).
        """
        if self.cache is None:
            return
        for key, _payload in pending[:-1]:
            self.cache.drop(key)  # the loop's discarded attempts never serve
        if pending:
            key, payload = pending[-1]
            if validated:
                self.cache.confirm(key, payload)
            else:
                self.cache.drop(key)

    # ---------- message shaping (D-07 verbatim re-attach) ----------

    @staticmethod
    def _verbatim_assistant(response) -> dict:
        """Re-attach the assistant message VERBATIM (tool_calls +
        reasoning_details untouched) so the loop's history stays exact."""
        message: dict = {"role": "assistant", "content": response.content or ""}
        if response.tool_calls:
            message["tool_calls"] = response.tool_calls
        if response.reasoning_details:
            message["reasoning_details"] = response.reasoning_details
        return message

    # ---------- prompt inputs (D-17/D-18 tokens) ----------

    def _briefing_text(self) -> str:
        if self.briefing is None:
            return "(briefing indisponível — degrade para o tema)"
        return json.dumps(self.briefing.model_dump(), ensure_ascii=False, indent=2)
