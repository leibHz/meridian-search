"""Scope agent — the first real vertical slice (PIPE-01).

`chat` contract: exactly ONE chained call (stage scope) with the topic+
style prompt produces a `Briefing` — objective, audience, scope and at
most 2 clarifying questions, each skippable because its default answer is
already embedded (the user may ignore them without penalty; the prompt
mandates that shape, D-17).

The provider request path stays the plan-01 guard chain; this agent owns
only what the chain cannot know (D-09 cache purity):

- after validation passes: `confirm` the EXACT chain-key row (payload in
  the LLM-shape codec so future cache hits normalize identically);
- after repair/validation failure: `drop` the row — an unvalidated or
  repair-failed payload can never be served;
- degradation is stage-LOCAL and typed (D-10 posture): the trace event is
  emitted WITH the deterministic warning and the typed `ScopeStageFailure`
  then stops the run cleanly inside the composition root — never a crash.

The validate→repair→validate rhythm is the bounded `core.repair` ladder:
it never invents content (delete-only + J-slices), so a payload that no
attempt can shape into a valid `Briefing` fails closed.
"""

from __future__ import annotations

from pydantic import ValidationError

from app.agents.base import BaseAgent
from app.models.schemas import Briefing
from core.repair import salvage

# Deterministic pt-BR degradation wording (fixed, not from the ladder —
# the ladder shapes syntax; this names the schema refusal that survived it).
R_BRIEFING_SCHEMA = "briefing inválido após reparo — esquema não aceitou a resposta"


class ScopeStageFailure(Exception):
    """Typed stage-local failure: the briefing never recovered (D-10)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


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


class ScopeAgent(BaseAgent):
    """Scope stage: one call, validated Briefing, cache confirm/drop."""

    def __init__(
        self,
        *,
        stage: str,
        settings,
        llm,
        trace,
        cache,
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
        if self.cache is None:
            raise ValueError(
                "ScopeAgent exige o CacheService — o confirm/drop pós-validação precisa existir"
            )
        self.briefing: Briefing | None = None

    def after_validation(self, messages: list[dict], response) -> str | None:
        """Post-validation outcome owner (D-09): confirm on success, drop on failure."""
        key = self.request_key(messages)
        briefing, warning = self._validate_repair_validate(response.content or "")
        if briefing is None:
            self.cache.drop(key)  # pending row never serves anything (PENDING-skip)
            self.stage_failure = ScopeStageFailure(warning or R_BRIEFING_SCHEMA)
            return warning or R_BRIEFING_SCHEMA  # forced warning in the trace event
        self.briefing = briefing
        self.cache.confirm(key, _llm_payload(response))  # validated: promote CONFIRMED
        return None

    def _validate_repair_validate(self, content: str) -> tuple[Briefing | None, str]:
        """Run JSON → validate, repair-ladder → validate; (briefing, warning)."""
        payload, warning = salvage(content)
        if isinstance(payload, dict):
            try:
                return Briefing.model_validate(payload), ""
            except ValidationError:
                return None, warning  # schema refusal survives wherever it struck
        return None, warning
