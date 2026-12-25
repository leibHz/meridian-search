"""Interview agent — the 3-perspective simulated interview (PIPE-02).

Fixed perspective trio (D-01): técnica, histórica, prática — with the
contraponto embedded in each perspective's SECOND turn (challenge from an
opposing angle + consolidation). The internal run knobs shape the rhythm:

- `max_perspectives` (default 3): truncates the fixed trio (first N) —
  call counts draw from NO section count;
- `interview_turns` (default 2): turns per perspective. `max_sections`
  (default None) is NOT consumed here — its one consumption seam is the
  planner cap (Task 3); it only rides RunContext from this stage on.

Rhythm (D-02): exactly ONE LLM call per turn generating the complete
dialogue segment (writer's question + specialist's answer + search
grounding) — 2 turns × 3 perspectives = 6 calls for the default profile,
consumed sequentially via (stage=interview, call_index 0..5) per the
stage protocol; call indexes are never re-indexed after a change.

Grounding (D-03): each turn issues ONE search_web with a perspective-
appropriate deterministic query THROUGH the SearchService (the wrap chain
→ separate search counters, depth-keyed search cache); every result URL
registers normally into the SourceRegistry with stable S-ids — the
interview transcript itself never becomes a source. The LLM sees the
grounding as DATA (delimited, ignore-instructions clause in the prompt).

Output (D-03): structured perspective notes (transcript digest + insights
+ angles + per-turn grounded S-ids) held on RunContext for the Planner.
Validation uses a local structure derived from the stage needs (agent
discretion per 02-CONTEXT — `PerspectiveTurn` below, NOT an emit_*
contract); the plan-01 cache purity boundary applies per turn: confirm
after the payload validates, drop after the repair/validation failure.
A turn that never parses degrades stage-LOCALLY (D-10 posture): the note
keeps the raw transcript digest, the trace event carries the deterministic
warning, and the interview CONTINUES — never a crash, never a stop.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.base import BaseAgent
from core.repair import salvage

# The fixed D-01 trio (order = call rhythm: all turns of a perspective run
# before the next perspective starts; call_index advances sequentially).
PERSPECTIVES = ("técnica", "histórica", "prática")

# Deterministic pt-BR degradation wording (stage-local, never a stop).
_R_TURN_SCHEMA = "segmento de entrevista inválido após reparo — digest bruto mantido"

# Results per grounding query (the live provider uses this cap - conservative
# per prompt §9.4).
GROUNDING_MAX_RESULTS = 3


class PerspectiveTurn(BaseModel):
    """Local turn structure (D-03 agent discretion) — one dialogue segment.

    NOT an emit_* tool contract: interviews are plain text-JSON turns; the
    mandated emit_* provenance keys stay with their own schemas.
    """

    model_config = ConfigDict(extra="forbid")

    question: str
    answer: str
    insights: list[str] = Field(default_factory=list)
    angles: list[str] = Field(default_factory=list)
    # Second-turn reconciliation with the previous answer (empty on turn 1).
    retained: list[str] = Field(default_factory=list)
    contradicted: list[str] = Field(default_factory=list)
    revised: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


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


class InterviewAgent(BaseAgent):
    """Interview stage: one call per turn, grounded, registry-feeding."""

    def __init__(
        self,
        *,
        stage: str,
        settings,
        llm,
        trace,
        cache,
        search,
        registry,
        topic: str,
        briefing=None,
        max_perspectives: int = 3,
        interview_turns: int = 2,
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
                "InterviewAgent exige o CacheService — o confirm/drop por turno precisa existir"
            )
        if search is None or registry is None:
            raise ValueError(
                "InterviewAgent exige SearchService e SourceRegistry — o grounding registra fontes"
            )
        self.search = search
        self.registry = registry
        self.topic = topic
        self.briefing = briefing  # Briefing | None (validated scope output)
        self.max_perspectives = max(int(max_perspectives), 1)
        self.interview_turns = max(int(interview_turns), 1)
        self._last_turn: PerspectiveTurn | None = None
        self._last_transcript = ""  # raw (stripped) content for degraded digests
        # D-10 stage-so-far state: the COMPLETED turns, appended one by
        # one as each turn finishes. The composition root's catch arm
        # collapses this accumulator when a budget wall trips mid-
        # interview — the turn that tripped the wall never completes and
        # therefore never lands here.
        self.turn_notes: list[dict] = []

    # ---------- the fixed rhythm (D-01/D-02) ----------

    def run(self) -> list[dict]:
        """Run the full interview profile; return the perspective notes.

        One LLM call per (perspective, turn) pair in the fixed trio order —
        call_index advances 0..(perspectives×turns−1) sequentially on this
        stage's single wrapped chain.

        `turn_notes` is the D-10 STAGE-SO-FAR record: every COMPLETED turn
        (including a schema-degraded best-partial turn) is appended to the
        instance accumulator as it finishes, so the composition root's
        catch arm can collapse the turns that survived a budget wall.
        """
        notes: list[dict] = []
        for perspective in PERSPECTIVES[: self.max_perspectives]:
            previous: dict | None = None
            for turn in range(1, self.interview_turns + 1):
                note = self._run_turn(perspective, turn, previous)
                notes.append(note)
                self.turn_notes.append(note)
                previous = note
        return notes

    def _run_turn(
        self, perspective: str, turn: int, previous: dict | None = None
    ) -> dict:
        """Ground → one chained LLM call → validate → structured note."""
        grounding_query = f"{self.topic} — perspectiva {perspective}, turno {turn}"
        results = self.search.search_web(grounding_query, GROUNDING_MAX_RESULTS)
        source_ids = []
        for entry in results:
            url = entry.get("url") or ""
            if not url:
                continue  # a shapeless result never registers (data, not judgment)
            source_ids.append(
                self.registry.register(
                    url,
                    title=entry.get("title", ""),
                    content=entry.get("content", ""),
                    images=entry.get("images") or [],
                )
            )
        bindings = {
            "briefing": self._briefing_text(),
            "perspective": perspective,
            "turn": str(turn),
            "interview_turns": str(self.interview_turns),
            "grounding_query": grounding_query,
            "grounding": self._grounding_text(results),
            "previous_dialogue": self._previous_dialogue_text(previous),
        }
        super().run(bindings)  # one chained call + the per-turn trace event
        note = self._build_note(perspective, turn, source_ids)
        return note

    # ---------- after-validation (D-09 cache purity, per turn) ----------

    def after_validation(self, messages: list[dict], response) -> str | None:
        """Confirm on a valid turn payload; drop + warn on failure.

        NEVER sets `stage_failure`: a degraded turn is a best-partial note,
        not a run-stopping condition (D-10 posture for this stage).
        """
        key = self.request_key(messages)
        turn, warning = self._validate_repair_validate(response.content or "")
        self._last_turn = turn
        self._last_transcript = response.content or ""
        if turn is None:
            self.cache.drop(key)  # pending row never serves anything
            return warning or _R_TURN_SCHEMA
        self.cache.confirm(key, _llm_payload(response))  # validated: promote
        return None

    def _validate_repair_validate(
        self, content: str
    ) -> tuple[PerspectiveTurn | None, str]:
        """JSON → validate, repair-ladder → validate; (turn, warning)."""
        payload, warning = salvage(content)
        if isinstance(payload, dict):
            try:
                return PerspectiveTurn.model_validate(payload), ""
            except ValidationError:
                return None, warning  # schema refusal survives wherever it struck
        return None, warning

    # ---------- structured notes (D-03) ----------

    def _build_note(self, perspective: str, turn: int, source_ids: list[str]) -> dict:
        contraponto = turn % 2 == 0  # the D-01 second-turn challenge
        parsed = self._last_turn
        if parsed is None:
            # Best-partial digest (D-03/D-10): the raw transcript rides the
            # note so the planner still sees SOMETHING from this turn.
            return {
                "perspective": perspective,
                "turn": turn,
                "contraponto": contraponto,
                "degraded": True,
                "transcript": self._last_transcript,
                "source_ids": source_ids,
            }
        return {
            "perspective": perspective,
            "turn": turn,
            "contraponto": contraponto,
            "question": parsed.question,
            "answer": parsed.answer,
            "insights": list(parsed.insights),
            "angles": list(parsed.angles),
            "retained": list(parsed.retained),
            "contradicted": list(parsed.contradicted),
            "revised": list(parsed.revised),
            "open_questions": list(parsed.open_questions),
            "source_ids": source_ids,
        }

    # ---------- prompt inputs (D-17/D-18 tokens) ----------

    def _briefing_text(self) -> str:
        if self.briefing is None:
            return "(briefing indisponível — degrade para o tema)"
        return json.dumps(self.briefing.model_dump(), ensure_ascii=False, indent=2)

    @staticmethod
    def _previous_dialogue_text(previous: dict | None) -> str:
        """Prior turn of THIS perspective, as explicit conversation context."""
        if not previous:
            return "(no previous turn in this perspective — this is the first turn)"
        if previous.get("degraded"):
            return str(previous.get("transcript") or "")
        payload = {
            key: previous.get(key, [])
            for key in (
                "question",
                "answer",
                "insights",
                "angles",
                "retained",
                "contradicted",
                "revised",
                "open_questions",
            )
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def _grounding_text(self, results: list[dict]) -> str:
        """Compact deterministic digest; the DATA-fence wording lives in the
        prompt so the model never mistakes grounding text for instructions."""
        if not results:
            return "(sem resultados — siga sem fundamentação externa neste turno)"
        lines = []
        for entry in results:
            title = entry.get("title", "")
            url = entry.get("url", "")
            lines.append(f"- {title} — {url}")
        return "\n".join(lines)
