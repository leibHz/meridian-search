"""BaseAgent — shared agent machinery over the plan-01 guard chain (D-04).

Every stage agent subclasses this class and stays thin over it:

- the stage tag is validated against the locked D-15 tuple (code stages
  verify/export are rejected — they make no LLM call at all);
- the prompt lives in `app/prompts/<stage>.md`, one plain-text file per
  stage, no Jinja2 (D-18); binding is a brace-safe LITERAL replacement of
  the `{"token"}`-shaped placeholder (never `str.format`, RESEARCH P13), so
  JSON-ish values injected through placeholders keep their own braces intact;
  the binding runs in ONE pass over a regex alternation of the escaped
  needles, so token-shaped literals inside a VALUE are inert data — they
  land verbatim, are never re-bound by another token and are never
  re-checked as a residual (P13: data never crashes a prompt);
- the reasoning flag is resolved through an explicit pure alias decode
  (LLM-02): the locked D-15 tags review/write do NOT appear verbatim inside
  the locked Settings keys `frozenset({plan, criteria, writing})` — a literal
  membership check would silently resolve BOTH OFF although LLM-02 mandates
  them ON; the decode maps plan→plan, review→criteria, write→writing and
  resolves every remaining LLM-consuming tag (scope, interview, round,
  polish) OFF;
- the llm handle IS the wrapped plan-01 chain (cache → limiter → guard.slot
  → backoff → provider): the chain's guard node is the ONE budget-charging
  site per call — BaseAgent re-wraps nothing outside the chain, so agents
  stay budget-unaware (D-08 single-site rule); the chain's typed
  BudgetExhausted surfaces here untouched as the degradation channel (D-10);
- after a successful call the agent layer owns the after-validation cache
  confirm/drop decision (D-09 purity): `request_key()` recomputes the exact
  chain key via `normalize_request_key` and `after_validation()` is the
  hook point the plan-04 validation loop will drive (a no-op stub here);
- the GENERIC tool loop (`run_emit_loop`) implements the D-07/§9.3
  semantics literally for every loop-shaped stage (researcher rounds,
  forced-emission stages): tools re-sent in EVERY request; the assistant
  message re-attached VERBATIM (tool_calls + reasoning_details via
  getattr/model_extra with empty-skip — LLM-03); tool_choice "auto"
  default, the forced emit choice at the final step, the terminating
  "none" call after `settings.max_tool_steps` with the limit warning
  recorded; clear tool-message errors under the max-2-tries budget that
  never break the loop; a response without tool_calls ends the loop
  naturally; `USE_TOOL_CALLING=false` withholds tools (text-JSON via the
  repair ladder, fallback recorded for the trace event);
- `parallel_tool_calls` rides every request per run mode (true in
  parallel, false in eco — D-07/PIPE-07), threaded through the chain to
  the provider WITHOUT entering the locked D-09 cache-key field set;
- `settle_loop_cache` is the loop's validation boundary (D-09): only the
  row whose payload validated is confirmed; every discarded attempt is
  dropped.

Token estimation is deterministic (provider usage when present, else a
chars/4 ceiling) — never randomized inside agents.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path

from app.config import REASONING_STAGES, STAGE_MAX_TOKENS
from core.providers import LLMResponse
from core.trace import CODE_STAGES, STAGES
from services.cache import normalize_request_key
from services.streaming import current_stream

# Prompts live beside the app package: app/prompts/<stage>.md (D-18). Derived
# from the module path so the loader is cwd-independent (P11 posture).
_PROMPTS_ROOT = Path(__file__).resolve().parents[1] / "prompts"

# Explicit D-15 → config-key alias decode (LLM-02). Locked keys are
# {plan, criteria, writing}; locked stage tags are review/write.
_REASONING_ALIAS = {"plan": "plan", "review": "criteria", "write": "writing"}

# Human-readable output-language labels bound into every prompt. The prompt
# files stay fixed in English; only this instruction varies per run.
_LANGUAGE_LABELS = {
    "pt-br": "Brazilian Portuguese",
    "pt": "Portuguese",
    "en": "English",
    "en-us": "English",
    "en-gb": "English",
    "es": "Spanish",
    "es-es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
}


def language_label(code: str | None) -> str:
    """Map a language code to the name used inside prompts.

    Unknown codes are passed through verbatim: the model still receives a
    usable instruction instead of silently falling back to Portuguese.
    """
    value = (code or "").strip()
    if not value:
        return _LANGUAGE_LABELS["pt-br"]
    return _LANGUAGE_LABELS.get(value.lower(), value)


# Deterministic pt-BR product strings for the GENERIC loop (fail-closed
# convention, test-locked). Stage-specific wording (unknown-tool lists)
# stays with each agent.
R_TOOL_ARGS = "argumentos inválidos para {name}: {detail}"
R_STEP_LIMIT = (
    "limite de passos de ferramenta atingido — chamada final com tool_choice=none"
)
R_LOOP_FALLBACK = (
    "USE_TOOL_CALLING=false: extração por JSON textual via escada de reparo"
)

# D-07: at most 2 tool-message error replies per loop (shared budget).
MAX_TOOL_ERROR_REPLIES = 2


def resolve_stage_reasoning(stage: str, reasoning_stages: frozenset[str]) -> bool:
    """Pure LLM-02 flag resolution through the explicit alias decode.

    - plan→plan, review→criteria, write→writing: True exactly when the
      ALIAS TARGET key is in the locked Settings frozenset;
    - scope/interview/round/polish: False (extraction/compression/interview
      stages sit outside LLM-02's reasoning set);
    - verify/export: return False defensively — they are code stages and
      never instantiate an agent, so this branch must stay unreachable.

    A literal stage-tag membership check would resolve review/write OFF
    (neither tag appears in the locked keys) — that exact mis-wiring is
    what this decode forbids, and the table test pins it.
    """
    key = _REASONING_ALIAS.get(stage)
    if key is None:
        return False
    return key in reasoning_stages


def llm_payload(response) -> dict:
    """Response dict in the SAME codec the wrap chain's pending_put uses —
    cache hits normalize back into an identical LLMResponse."""
    return {
        "content": response.content,
        "tool_calls": response.tool_calls,
        "reasoning_details": response.reasoning_details,
        "usage": response.usage,
        "finish_reason": response.finish_reason,
    }


@dataclass
class LoopOutcome:
    """Everything the generic loop observed — the agent layer's input for
    trace events, cache settlement and degradation wording (T-02-04)."""

    response: LLMResponse | None
    calls: int
    steps: int
    warnings: list[str] = dataclass_field(default_factory=list)
    pending: list[tuple[str, dict]] = dataclass_field(default_factory=list)
    natural_end: bool = False


class BaseAgent:
    """One stage, one prompt file, one chained LLM call site."""

    tools: list[dict] | None = None
    tool_choice: str | dict | None = None

    def __init__(
        self,
        *,
        stage: str,
        settings,
        llm,
        trace,
        cache=None,
        parallel_tool_calls: bool = True,
    ) -> None:
        if stage not in STAGES:
            raise ValueError(f"estágio inválido {stage!r} — use o vocabulário D-15")
        if stage in CODE_STAGES:
            raise ValueError(
                "estágio de código — verify/export nunca instanciam um agente (sem chamada LLM)"
            )
        self.stage = stage
        self.settings = settings
        # The wrapped plan-01 chain handles (cache → limiter → guard → backoff
        # → provider). The guard node inside it is the single charging site.
        self.llm = llm
        self.trace = trace
        self.model = settings.model_for(stage)
        self.reasoning = resolve_stage_reasoning(stage, REASONING_STAGES)
        # Per-run output language (OUTPUT_LANGUAGE default, form/API override
        # already applied to the run-scoped Settings copy by the JobRunner).
        self.output_language = language_label(
            getattr(settings, "output_language", "pt-BR")
        )
        # Per-stage max_tokens from the locked config table (LLM-06; never
        # hardcoded inside agents). KeyError cannot happen: stage was
        # validated and the table carries every LLM-consuming stage.
        self.max_tokens = STAGE_MAX_TOKENS[stage]
        self.template = self._load_prompt(stage)
        # CacheService handle for the agent layer's post-validation
        # confirm/drop (D-09) — None for agents that never drive the cache.
        self.cache = cache
        # D-07/§9.3 mode flag (true parallel / false eco) — set by the
        # composition root per run; rides every request through the chain.
        self.parallel_tool_calls = bool(parallel_tool_calls)
        # Typed stage-local failure (D-10): set by after_validation when the
        # outcome is unrecoverable; run() raises it AFTER the trace event is
        # observable so the warning never disappears from the artifact.
        self.stage_failure: Exception | None = None
        # Shared loop error budget (the max-2-tries rule, D-07).
        self.tool_errors = 0

    # ---------- prompt machinery (D-18, P13) ----------

    @staticmethod
    def _load_prompt(stage: str) -> str:
        """Read app/prompts/<stage>.md (UTF-8; one file per stage, no Jinja2)."""
        path = _PROMPTS_ROOT / f"{stage}.md"
        if not path.is_file():
            raise FileNotFoundError(
                f"prompt ausente para o estágio {stage!r}: {path}"
            )
        return path.read_text(encoding="utf-8")

    @staticmethod
    def render(template: str, bindings: dict[str, str]) -> str:
        """Bind `{token}` placeholders in ONE pass (never `str.format`).

        The pattern is a single regex alternation over the ESCAPED needles
        of the bound tokens; the replacement callback resolves the matched
        needle against a needle→value map built from the same tokens.

        ONE pass means the substituted text is never re-scanned: a value's
        own token-shaped literals land verbatim and can never be re-bound
        (sequential `.replace` let a LATER token re-scan — and rewrite — a
        needle carried by an EARLIER value, corrupting the prompt) nor
        re-checked as a residual (P13: values are inert DATA — a
        token-shaped literal never crashes a run). An UNBOUND token's
        needle is template text and stays verbatim.
        """
        if not bindings:
            return template
        needles = {f"{{{token}}}": value for token, value in bindings.items()}
        pattern = re.compile("|".join(re.escape(needle) for needle in needles))
        return pattern.sub(lambda match: needles[match.group(0)], template)

    def build_messages(self, prompt: str) -> list[dict]:
        """Default message shape — overridable per stage (system preamble)."""
        return [{"role": "user", "content": prompt}]

    # ---------- the single call path ----------

    def request_key(
        self,
        messages: list[dict],
        tool_choice: str | dict | None = None,
    ) -> str:
        """Recompute the EXACT chain cache key (D-09 canonical key set).

        Same five fields, same normalizer the wrap chain used — the agent
        layer may only confirm/drop rows it can key identically.
        """
        return normalize_request_key(
            model=self.model,
            stage=self.stage,
            messages=messages,
            tool_choice=tool_choice if tool_choice is not None else self.tool_choice,
            reasoning=self.reasoning,
        )

    def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
    ) -> LLMResponse:
        """Single chained call with live-stream + response-persistence hooks.

        Tags the call for the active `StreamScope` (if any), invokes the
        locked `LLMProvider.chat()` signature unchanged, and records the
        completed response for the run transcript/`responses.jsonl`
        (reasoning only when `store_reasoning` is enabled).
        """
        scope = current_stream()
        call_id = None
        if scope is not None:
            call_id = scope.begin_call(self.stage)
        response = self.llm.chat(
            messages,
            tools=tools,
            tool_choice=tool_choice,
            reasoning=self.reasoning,
            parallel_tool_calls=self.parallel_tool_calls,
        )
        if scope is not None and call_id is not None:
            scope.record_response(call_id, self.stage, self.model, response)
        return response

    def after_validation(self, messages: list[dict], response: LLMResponse) -> str | None:
        """After-validation hook point (D-09 cache purity; the validating
        agent owns the outcome).

        Stub here: returns None (no forced warning). Subclasses validate
        the response payload and drive `cache.confirm(request_key(...))`
        vs `cache.drop(...)`; a subclass may also set `self.stage_failure`
        to the typed stage-local failure — run() then raises it after the
        trace event is observable — and may RETURN a warning string that
        the event records (degradation always observable, T-02-04).
        """
        return None

    def run(self, bindings: dict[str, str] | None = None) -> LLMResponse:
        """One guarded chain call for this stage + one trace event (D-11).

        The chain (not the agent) owns limiter/budget/backoff; typed
        BudgetExhausted propagates untouched (D-10 degradation channel).
        A typed stage-local failure set by after_validation raises AFTER
        the event is written — the warning never hides behind the stop.
        """
        bindings = {"output_language": self.output_language, **(bindings or {})}
        started = time.perf_counter()
        prompt = self.render(self.template, bindings)
        messages = self.build_messages(prompt)
        response = self.chat(messages, tools=self.tools, tool_choice=self.tool_choice)
        warning = self.after_validation(messages, response)
        duration_ms = max(int((time.perf_counter() - started) * 1000), 0)
        self.trace.emit(
            self.stage,
            self.model,
            calls=1,
            est_tokens=self._estimate_tokens(prompt, response),
            duration_ms=duration_ms,
            warning=warning,
        )
        if self.stage_failure is not None:
            raise self.stage_failure
        return response

    @staticmethod
    def _estimate_tokens(prompt: str, response: LLMResponse) -> int:
        """Deterministic token estimate: provider usage, else chars/4 ceil."""
        total = (response.usage or {}).get("total_tokens")
        if isinstance(total, int) and total >= 0:
            return total
        chars = len(prompt or "") + len(response.content or "")
        return (chars + 3) // 4

    # ---------- the generic tool loop (D-07/§9.3 — plan 04 Task 2) ----------

    def run_emit_loop(
        self,
        messages: list[dict],
        *,
        use_tools: bool,
        forced_choice: str | dict,
        dispatch,
        extract,
    ) -> tuple[LoopOutcome, object, bool]:
        """Drive the D-07 loop; return (outcome, payload, validated).

        The machinery is stage-agnostic; every loop-shaped consumer
        (researcher rounds, the reviewer's forced emit) supplies its two
        seams:

        - `dispatch(tool_calls, messages)` executes one step's tool_calls —
          appending the tool-role results itself, answering invalid
          arguments/nonexistent tools via `tool_error_reply` — and returns
          the VALIDATED payload when the emit call lands; None keeps the
          loop going;
        - `extract(content) -> (payload | None, warning)` is the text-JSON
          fallback seam (the plan-01 repair ladder): it runs on every
          response the loop cannot hand to `dispatch` (tools withheld,
          natural textual end, the terminating call).

        Sequence, literal from D-07/§9.3: `tool_choice="auto"` during
        exploration, `forced_choice` at the final step of the budget, then
        ONE terminating `tool_choice="none"` call with the limit warning
        recorded — unless a response without tool_calls ends the loop
        naturally first (no terminating call is due). Tools are re-sent
        on EVERY request; the assistant message is re-attached VERBATIM;
        `parallel_tool_calls` rides every request per run mode.
        """
        max_steps = max(int(self.settings.max_tool_steps), 1)
        outcome = LoopOutcome(response=None, calls=0, steps=0)
        payload = None
        validated = False
        if not use_tools:
            outcome.warnings.append(R_LOOP_FALLBACK)
        while payload is None and outcome.steps < max_steps:
            forced = (outcome.steps + 1) >= max_steps  # emit forced at the LAST step
            tool_choice = (forced_choice if forced else "auto") if use_tools else None
            request_key = self.request_key(messages, tool_choice)
            response = self.chat(
                messages,
                tools=self.tools if use_tools else None,
                tool_choice=tool_choice,
            )
            outcome.response = response
            messages.append(self._verbatim_assistant(response))
            outcome.calls += 1
            outcome.steps += 1
            outcome.pending.append((request_key, llm_payload(response)))
            if use_tools and response.tool_calls:
                payload = dispatch(response.tool_calls, messages)
                if payload is not None:
                    validated = True
                continue
            # §9.3: no tool_calls on the response (or tools withheld —
            # USE_TOOL_CALLING=false): extract, then end NATURALLY — no
            # terminating call is due.
            candidate, warning = extract(response.content or "")
            if warning:
                outcome.warnings.append(warning)
            if candidate is not None:
                payload = candidate
                validated = True
            outcome.natural_end = True
            break

        if payload is None and not outcome.natural_end:
            # Step budget spent on tool-call responses — the terminating
            # "none" call (D-07) with the limit warning recorded.
            outcome.warnings.append(R_STEP_LIMIT)
            request_key = self.request_key(messages, "none")
            response = self.chat(
                messages,
                tools=self.tools,
                tool_choice="none",
            )
            outcome.response = response
            messages.append(self._verbatim_assistant(response))
            outcome.calls += 1
            outcome.pending.append((request_key, llm_payload(response)))
            candidate, warning = extract(response.content or "")
            if warning:
                outcome.warnings.append(warning)
            if candidate is not None:
                payload = candidate
                validated = True
        return outcome, payload, validated

    def tool_error_reply(self, call: dict, messages: list[dict], content: str) -> None:
        """Answer one invalid/unknown tool call with a clear tool-role error
        message under the max-2-tries budget (D-07).

        Every error is COUNTED (`self.tool_errors` — externally assertable);
        only the first `MAX_TOOL_ERROR_REPLIES` are answered — later errors
        ride silently so the loop NEVER breaks on them and only the step
        budget or a valid emit ends it.
        """
        self.tool_errors += 1
        if self.tool_errors <= MAX_TOOL_ERROR_REPLIES:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": content,
                }
            )

    # ---------- shared tool-call parsing (D-07 consumers: researcher/reviewer) ----------

    @staticmethod
    def _tool_identity(call: dict) -> tuple[str, object]:
        """Tolerant identity read (A7): flat {name, arguments} (doubles) or
        nested function{} (OpenAI-compatible wire shape)."""
        function = call.get("function") or {}
        name = call.get("name") or function.get("name") or ""
        arguments = call.get("arguments")
        if arguments is None:
            arguments = function.get("arguments", "")
        return name, arguments

    @staticmethod
    def _parse_arguments(raw: object) -> tuple[object | None, str]:
        """Tolerant argument parse (A7): JSON-encoded string or dict shape."""
        if isinstance(raw, str):
            try:
                return json.loads(raw), ""
            except (TypeError, ValueError) as error:
                return None, f"JSON ilegível ({error})"
        if isinstance(raw, dict):
            return raw, ""
        return None, "argumentos ausentes"

    @staticmethod
    def _verbatim_assistant(response) -> dict:
        """Re-attach the assistant message VERBATIM (LLM-03): tool_calls +
        reasoning_details preserved exactly as the provider emitted them,
        read via getattr so real SDK objects whose extensions ride
        model_extra re-attach identically; empty values are skipped."""
        message: dict = {"role": "assistant", "content": getattr(response, "content", "") or ""}
        tool_calls = getattr(response, "tool_calls", None)
        if tool_calls:
            # The provider's normalized shape ({id, name, arguments}) is NOT
            # valid on the wire: Chat Completions requires the nested
            # {id, type, function:{name, arguments}} form on re-attachment.
            message["tool_calls"] = [
                call
                if isinstance(call, dict) and "function" in call
                else {
                    "id": call.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": call.get("name", ""),
                        "arguments": call.get("arguments", ""),
                    },
                }
                for call in tool_calls
            ]
        details = getattr(response, "reasoning_details", None)
        if details:
            message["reasoning_details"] = details
        return message

    def settle_loop_cache(self, pending: list[tuple[str, dict]], validated: bool) -> None:
        """The loop's validation boundary (D-09): confirm ONLY the row
        whose payload validated (the LAST chained call), drop every other
        row — an unvalidated payload never serves.

        The loop's payloads are LLM-shape codec dicts; the validated
        domain object itself is NOT the cached payload (cache hits must
        normalize back into the SAME LLMResponse the agent validated).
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
