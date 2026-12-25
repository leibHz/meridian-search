"""Interview second turn receives the previous dialogue as context."""

from __future__ import annotations

import json

from app.agents.interview import InterviewAgent
from app.config import Settings
from core.providers import LLMResponse


class _LLM:
    def __init__(self):
        self.requests: list[list[dict]] = []

    @property
    def calls(self) -> int:
        return len(self.requests)

    def chat(
        self,
        messages,
        tools=None,
        tool_choice=None,
        reasoning=False,
        parallel_tool_calls=None,
    ):
        self.requests.append(messages)
        turn = len(self.requests)
        payload = {
            "question": f"pergunta {turn}",
            "answer": f"resposta {turn}",
            "insights": [f"insight {turn}"],
            "angles": [f"angulo {turn}"],
            "retained": ["mantido"] if turn > 1 else [],
            "contradicted": ["contradito"] if turn > 1 else [],
            "revised": ["revisado"] if turn > 1 else [],
            "open_questions": ["aberta"] if turn > 1 else [],
        }
        return LLMResponse(
            content=json.dumps(payload, ensure_ascii=False),
            tool_calls=None,
            reasoning_details=None,
            usage={},
            finish_reason="stop",
        )


class _Cache:
    def confirm(self, *args, **kwargs):
        return None

    def drop(self, *args, **kwargs):
        return None


class _Search:
    def search_web(self, query, max_results=5):
        return []


class _Registry:
    def register(self, *args, **kwargs):
        return "S1"


class _Trace:
    def emit(self, *args, **kwargs):
        return None


def _agent(llm) -> InterviewAgent:
    return InterviewAgent(
        stage="interview",
        settings=Settings(_env_file=None, llm_model="vendor/model"),
        llm=llm,
        trace=_Trace(),
        cache=_Cache(),
        search=_Search(),
        registry=_Registry(),
        topic="tema",
        max_perspectives=1,
        interview_turns=2,
    )


def _prompt(messages: list[dict]) -> str:
    return messages[0]["content"]


def test_second_turn_receives_previous_dialogue_and_reconciles() -> None:
    llm = _LLM()
    notes = _agent(llm).run()

    assert llm.calls == 2
    assert len(notes) == 2
    assert notes[0]["retained"] == []
    assert notes[1]["retained"] == ["mantido"]
    assert notes[1]["contradicted"] == ["contradito"]
    assert notes[1]["revised"] == ["revisado"]
    assert notes[1]["open_questions"] == ["aberta"]

    first_prompt = _prompt(llm.requests[0])
    second_prompt = _prompt(llm.requests[1])

    # Turn 1 has no previous dialogue to reconcile against.
    assert "no previous turn in this perspective" in first_prompt
    assert "resposta 1" not in first_prompt

    # Turn 2 carries the full previous segment as explicit conversation
    # context: the specialist must see what it already answered.
    assert "resposta 1" in second_prompt
    assert "pergunta 1" in second_prompt
    assert "insight 1" in second_prompt
    for key in ("retained", "contradicted", "revised", "open_questions"):
        assert key in second_prompt
    assert "Reconciliation rule" in second_prompt


def test_each_perspective_starts_a_fresh_dialogue() -> None:
    llm = _LLM()
    agent = InterviewAgent(
        stage="interview",
        settings=Settings(_env_file=None, llm_model="vendor/model"),
        llm=llm,
        trace=_Trace(),
        cache=_Cache(),
        search=_Search(),
        registry=_Registry(),
        topic="tema",
        max_perspectives=2,
        interview_turns=2,
    )

    agent.run()

    # Perspective 2's first turn must not inherit perspective 1's dialogue.
    third_prompt = _prompt(llm.requests[2])
    assert "no previous turn in this perspective" in third_prompt
    assert "resposta 2" not in third_prompt
