"""Agent-loop machinery contract — the D-07/LLM-04/LLM-03 literal semantics.

The GENERIC loop machinery lives on BaseAgent (plan-04 Task 2); the
researcher (Task 1) and the reviewer (Task 3) are its consumers. Proven
behaviors of app/agents/base.py:

- tools are re-sent in EVERY request of the loop (never optimized away);
- the assistant message is re-attached VERBATIM between steps: the
  tool_calls array and reasoning_details preserved exactly as the
  provider emitted them (LLM-03) — including objects whose extras ride
  model_extra, with empty values skipped;
- tool_choice: "auto" default during exploration, the forced emit choice
  at the final step, and the terminating "none" call after the step
  budget (MAX_TOOL_STEPS=4) with the limit warning recorded;
- invalid tool arguments and nonexistent tools get clear tool-message
  errors under the max-2-tries budget — the loop never breaks on them;
- a response without tool_calls ends the loop naturally (§9.3) — no
  terminating call is due;
- USE_TOOL_CALLING=false: the same stage runs text-JSON prompting with
  tools withheld; the machinery records the fallback for the trace event
  (LLM-04/LLM-07);
- the loop's cache settlement is the validation boundary (D-09): only
  the validated row is confirmed; every discarded attempt is dropped;
- parallel_tool_calls rides the request per mode (true in parallel,
  false in eco — D-07/PIPE-07) without touching the locked D-09 key set.

The machinery tests drive a test-local BaseAgent harness with a scripted
provider double (loop mechanics only, no network). The live end-to-end
integration lives in test_pipeline_live.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict

REPO_ROOT = Path(__file__).resolve().parents[1]

from app.config import Settings  # noqa: E402
from core.providers import LLMResponse  # noqa: E402
from services.cache import CacheService  # noqa: E402

_SETTINGS = Settings(_env_file=None)
_FORCED = {"type": "function", "function": {"name": "emit_payload"}}


class ScriptedLLM:
    """Provider double: replays scripted LLMResponses, records requests."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []

    def chat(
        self,
        messages,
        tools=None,
        tool_choice=None,
        reasoning=False,
        parallel_tool_calls=None,
    ):
        self.requests.append(
            {
                "messages": json.loads(json.dumps(messages)),
                "tools": tools,
                "tool_choice": tool_choice,
                "reasoning": reasoning,
                "parallel_tool_calls": parallel_tool_calls,
            }
        )
        if self.responses:
            return self.responses.pop(0)
        return LLMResponse(content="", tool_calls=None, reasoning_details=None, usage={}, finish_reason="stop")


def response(
    content: str = "",
    tool_calls: list[dict] | None = None,
    reasoning_details: list | None = None,
) -> LLMResponse:
    return LLMResponse(
        content=content,
        tool_calls=tool_calls,
        reasoning_details=reasoning_details,
        usage={"input_tokens": 10, "output_tokens": 5},
        finish_reason="tool_calls" if tool_calls else "stop",
    )


def make_harness(llm: ScriptedLLM, *, parallel_tool_calls: bool = True):
    """Test-local BaseAgent harness driving the generic loop machinery."""
    from app.agents.base import BaseAgent  # in-function: RED sentinel

    class LoopHarness(BaseAgent):
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "side_tool",
                    "description": "ferramenta secundária do harness",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "emit_payload",
                    "description": "emite o payload estruturado do harness",
                    "parameters": {"type": "object", "properties": {"value": {"type": "string"}}},
                },
            },
        ]

    agent = LoopHarness(
        stage="scope",
        settings=_SETTINGS,
        llm=llm,
        trace=_NullTrace(),
        parallel_tool_calls=parallel_tool_calls,
    )
    return agent


class _NullTrace:
    def emit(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


def emit_call(value: str = "ok", call_id: str = "call_emit") -> dict:
    return {
        "id": call_id,
        "name": "emit_payload",
        "arguments": json.dumps({"value": value}),
    }


def side_call(call_id: str = "call_side") -> dict:
    return {"id": call_id, "name": "side_tool", "arguments": "{}"}


# ---------- tools re-sent in EVERY request (D-07/§9.3 step 3) ----------


def test_tools_are_resent_in_every_request_of_the_loop() -> None:
    from app.agents.base import BaseAgent  # in-function: run_emit_loop RED sentinel

    llm = ScriptedLLM(
        [response(tool_calls=[side_call()]), response(tool_calls=[emit_call()])]
    )
    agent = make_harness(llm)

    def dispatch(tool_calls, messages):
        for call in tool_calls:
            if call["name"] == "emit_payload":
                return json.loads(call["arguments"])["value"]
            messages.append(
                {"role": "tool", "tool_call_id": call["id"], "content": "resultado"}
            )
        return None

    messages = agent.build_messages("prompt do harness")
    _outcome, payload, validated = agent.run_emit_loop(
        messages, use_tools=True, forced_choice=_FORCED,
        dispatch=dispatch, extract=lambda _content: (None, ""),
    )

    assert payload == "ok" and validated is True
    assert len(llm.requests) == 2
    for request in llm.requests:
        names = [tool["function"]["name"] for tool in request["tools"]]
        assert names == ["side_tool", "emit_payload"]  # NEVER dropped mid-loop


# ---------- verbatim re-attach: tool_calls + reasoning_details (LLM-03) ----------


def test_assistant_message_reattached_verbatim_including_reasoning_details() -> None:
    from app.agents.base import BaseAgent  # in-function: run_emit_loop RED sentinel

    tool_calls = [side_call()]
    details = [{"type": "reasoning.summary", "summary": "decidir buscar", "content": None}]
    llm = ScriptedLLM(
        [response(tool_calls=tool_calls, reasoning_details=details), response(tool_calls=[emit_call()])]
    )
    agent = make_harness(llm)
    messages = agent.build_messages("prompt do harness")
    agent.run_emit_loop(
        messages,
        use_tools=True,
        forced_choice=_FORCED,
        dispatch=lambda _calls, _messages: None,
        extract=lambda _content: (None, ""),
    )

    reattached = llm.requests[1]["messages"][1]
    assert reattached["role"] == "assistant"
    assert reattached["tool_calls"] == [
        {"id": "call_side", "type": "function", "function": {"name": "side_tool", "arguments": "{}"}}
    ]  # normalized flat calls rebuilt into the wire shape
    assert reattached["reasoning_details"] == details  # LLM-03: byte-identical payload


def test_verbatim_reattach_reads_model_extra_and_skips_empty() -> None:
    """Real SDK objects carry extensions on model_extra (openai 3.x pydantic
    surface): the re-attach resolves them via getattr and skips empties."""
    from app.agents.base import BaseAgent  # in-function: _verbatim_assistant RED sentinel

    class ProviderShape(BaseModel):
        model_config = ConfigDict(extra="allow")

        content: str = ""
        tool_calls: list | None = None

    with_details = ProviderShape(content="texto", tool_calls=[side_call()])
    with_details.reasoning_details = [{"type": "reasoning.text", "text": "raciocínio"}]
    message = BaseAgent._verbatim_assistant(with_details)
    assert message["reasoning_details"] == [{"type": "reasoning.text", "text": "raciocínio"}]
    assert message["tool_calls"] == [
        {"id": "call_side", "type": "function", "function": {"name": "side_tool", "arguments": "{}"}}
    ]

    empty = ProviderShape(content="texto")
    empty.reasoning_details = []
    message = BaseAgent._verbatim_assistant(empty)
    assert "reasoning_details" not in message  # empty-skip
    assert "tool_calls" not in message


# ---------- tool_choice policy: auto → forced at final step → none ----------


def test_tool_choice_auto_then_forced_then_none_after_step_budget() -> None:
    from app.agents.base import BaseAgent  # in-function: run_emit_loop RED sentinel

    llm = ScriptedLLM(
        [
            response(tool_calls=[emit_call("ruim-1")]),
            response(tool_calls=[emit_call("ruim-2")]),
            response(tool_calls=[emit_call("ruim-3")]),
            response(tool_calls=[emit_call("ruim-4")]),
            response(content="resposta final sem payload"),
        ]
    )
    agent = make_harness(llm)
    messages = agent.build_messages("prompt do harness")
    outcome, payload, _validated = agent.run_emit_loop(
        messages,
        use_tools=True,
        forced_choice=_FORCED,
        dispatch=lambda _calls, _messages: None,  # nothing validates
        extract=lambda _content: (None, ""),
    )

    assert payload is None and outcome.natural_end is False
    choices = [request["tool_choice"] for request in llm.requests]
    assert choices == ["auto", "auto", "auto", _FORCED, "none"]  # D-07 sequence
    assert outcome.calls == 5  # 4 steps + the terminating call
    assert any("limite de passos" in warning for warning in outcome.warnings)


# ---------- invalid args / unknown tools: clear errors, max 2 replies ----------


def test_tool_error_replies_cap_at_two_and_never_break_the_loop() -> None:
    from app.agents.base import BaseAgent  # in-function: tool_error_reply RED sentinel

    llm = ScriptedLLM(
        [
            response(tool_calls=[emit_call("a")]),
            response(tool_calls=[side_call("ghost-1")]),
            response(tool_calls=[emit_call("b")]),
            response(tool_calls=[side_call("ghost-2")]),
            response(content="fim"),
        ]
    )
    agent = make_harness(llm)
    messages = agent.build_messages("prompt do harness")
    errors_seen = 0

    def dispatch(tool_calls, messages):
        nonlocal errors_seen
        for call in tool_calls:
            errors_seen += 1
            agent.tool_error_reply(call, messages, f"erro claro {errors_seen}")
        return None

    agent.run_emit_loop(
        messages, use_tools=True, forced_choice=_FORCED, dispatch=dispatch,
        extract=lambda _content: (None, ""),
    )

    tool_messages = [m for m in messages if m.get("role") == "tool"]
    assert len(tool_messages) == 2  # the max-2-tries budget (D-07)
    assert errors_seen == 4  # later errors counted, never answered
    assert len(llm.requests) == 5  # the loop never broke on them


# ---------- natural end: no-tool_calls response closes the loop (§9.3) ----------


def test_response_without_tool_calls_ends_the_loop_naturally() -> None:
    from app.agents.base import BaseAgent  # in-function: run_emit_loop RED sentinel

    llm = ScriptedLLM([response(content="o modelo terminou sem ferramentas")])
    agent = make_harness(llm)
    messages = agent.build_messages("prompt do harness")
    outcome, payload, _validated = agent.run_emit_loop(
        messages,
        use_tools=True,
        forced_choice=_FORCED,
        dispatch=lambda _calls, _messages: pytest.fail("dispatch não deveria rodar"),
        extract=lambda _content: (None, ""),
    )

    assert outcome.natural_end is True
    assert outcome.calls == 1  # no terminating "none" call is due
    assert len(llm.requests) == 1
    assert payload is None


# ---------- USE_TOOL_CALLING=false: text-JSON fallback (LLM-04/LLM-07) ----------


def test_use_tool_calling_false_withholds_tools_and_records_fallback() -> None:
    from app.agents.base import BaseAgent  # in-function: run_emit_loop RED sentinel

    fenced = "```json\n" + json.dumps({"value": "extraído"}) + "\n```"
    llm = ScriptedLLM([response(content=fenced)])
    agent = make_harness(llm)
    messages = agent.build_messages("prompt do harness")

    def extract(content: str):
        text = content.split("```json\n", 1)[1].rsplit("\n```", 1)[0]
        return json.loads(text), ""

    outcome, payload, validated = agent.run_emit_loop(
        messages, use_tools=False, forced_choice=_FORCED, dispatch=lambda *_: None,
        extract=extract,
    )

    assert payload == {"value": "extraído"} and validated is True
    request = llm.requests[0]
    assert request["tools"] is None and request["tool_choice"] is None  # withheld
    assert any("USE_TOOL_CALLING=false" in warning for warning in outcome.warnings)


# ---------- the loop's cache settlement is the validation boundary (D-09) ----------


def test_settle_loop_cache_confirms_only_the_validated_row(tmp_path) -> None:
    from app.agents.base import BaseAgent  # in-function: settle_loop_cache RED sentinel

    class LoopHarness(BaseAgent):
        pass

    agent = LoopHarness(stage="scope", settings=_SETTINGS, llm=ScriptedLLM([]), trace=_NullTrace())
    cache = CacheService(tmp_path / "app.db")
    agent.cache = cache
    pending = [
        ("key-descartada-1", {"content": "tentativa 1"}),
        ("key-descartada-2", {"content": "tentativa 2"}),
        ("key-validada", {"content": "válida"}),
    ]
    for key, payload in pending:  # rows as the chain's pending_put leaves them
        cache.pending_put(key, "scope", payload)

    agent.settle_loop_cache(pending, validated=True)

    assert cache.lookup("key-validada") == {"content": "válida"}  # promoted
    assert cache.lookup("key-descartada-1") is None  # discarded attempts never serve
    assert cache.lookup("key-descartada-2") is None

    for key, payload in pending:  # rebuild, then the failed-validation path
        cache.pending_put(key, "scope", payload)
    agent.settle_loop_cache(pending, validated=False)
    for key, _payload in pending:
        assert cache.lookup(key) is None  # an unvalidated payload never serves


# ---------- parallel_tool_calls rides the request per mode (D-07/PIPE-07) ----------


def test_loop_passes_parallel_tool_calls_flag_to_the_provider() -> None:
    from app.agents.base import BaseAgent  # in-function: RED sentinel

    llm = ScriptedLLM([response(tool_calls=[emit_call()]), response(content="fim")])
    agent = make_harness(llm, parallel_tool_calls=False)
    messages = agent.build_messages("prompt do harness")
    agent.run_emit_loop(
        messages, use_tools=True, forced_choice=_FORCED,
        dispatch=lambda _calls, _messages: "ok", extract=lambda _content: (None, ""),
    )
    assert all(
        request["parallel_tool_calls"] is False for request in llm.requests
    )  # eco shape: one call at a time (D-07/PIPE-07)

    llm_parallel = ScriptedLLM([response(content="fim")])
    agent_parallel = make_harness(llm_parallel, parallel_tool_calls=True)
    agent_parallel.run_emit_loop(
        agent_parallel.build_messages("prompt"),
        use_tools=True, forced_choice=_FORCED,
        dispatch=lambda _calls, _messages: None, extract=lambda _content: (None, ""),
    )
    assert llm_parallel.requests[0]["parallel_tool_calls"] is True


def test_single_call_path_passes_parallel_tool_calls_flag() -> None:
    from app.agents.base import BaseAgent  # in-function: RED sentinel

    llm = ScriptedLLM([response(content="resposta única")])
    agent = make_harness(llm, parallel_tool_calls=False)
    agent.run({})
    assert llm.requests[0]["parallel_tool_calls"] is False


def test_verbatim_assistant_rebuilds_wire_tool_call_shape() -> None:
    from app.agents.base import BaseAgent
    from core.providers import LLMResponse

    response = LLMResponse(
        content="",
        tool_calls=[{"id": "call_1", "name": "search_web", "arguments": '{"query": "x"}'}],
        reasoning_details=None,
        usage={},
        finish_reason="tool_calls",
    )
    message = BaseAgent._verbatim_assistant(response)
    call = message["tool_calls"][0]
    assert call["type"] == "function"
    assert call["id"] == "call_1"
    assert call["function"]["name"] == "search_web"
    assert call["function"]["arguments"] == '{"query": "x"}'
