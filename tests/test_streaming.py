"""Streaming mode: provider deltas, live gating, persistence and cancellation."""

from __future__ import annotations

import json

import pytest

from app.agents.base import BaseAgent
from app.config import Settings
from app.models.event import EventStore
from app.pipeline import PipelineRunner, RunContext
from core.providers import LLMResponse
from core.trace import ensure_run_folder
from services.budget import ProviderBackoff, ProviderRateLimitError
from services.live import OpenAICompatibleLLM
from services.streaming import (
    RunCancelled,
    StreamScope,
    activate_stream,
    current_stream,
)


def _chunk(delta=None, finish_reason=None, usage=None):
    choice = {"delta": delta or {}}
    if finish_reason is not None:
        choice["finish_reason"] = finish_reason
    chunk = {"choices": [choice]}
    if usage is not None:
        chunk["usage"] = usage
    return chunk


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = chunks
        self.closed = False

    def __iter__(self):
        return iter(self._chunks)

    def close(self):
        self.closed = True


class _StreamClient:
    def __init__(self, stream=None, error=None):
        self.stream = stream
        self.error = error
        self.calls = []
        self.chat = self
        self.completions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.stream


def _stream_chunks():
    return [
        _chunk({"reasoning_details": [{"type": "reasoning.text", "text": "detalhe"}]}),
        _chunk({"content": "<thi"}),
        _chunk({"content": "nk>pens"}),
        _chunk({"content": "a</think"}),
        _chunk({"content": ">Resposta"}),
        _chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_1",
                        "function": {"name": "emit", "arguments": '{"a":'},
                    }
                ]
            }
        ),
        _chunk(
            {
                "tool_calls": [
                    {"index": 0, "function": {"arguments": "1}"}}
                ]
            }
        ),
        _chunk({}, finish_reason="tool_calls", usage={"total_tokens": 9}),
    ]


def test_provider_streams_deltas_and_normalizes_response() -> None:
    stream = _FakeStream(_stream_chunks())
    client = _StreamClient(stream=stream)
    provider = OpenAICompatibleLLM(client, "vendor/model", reasoning_style="none")
    live: list[dict] = []
    scope = StreamScope(run_id="r1", emit_live=live.append, show_thinking=True)
    scope.begin_call("plan")

    with activate_stream(scope):
        response = provider.chat(
            [{"role": "user", "content": "oi"}],
            tools=[{"type": "function", "function": {"name": "emit"}}],
            tool_choice="auto",
        )

    assert client.calls[0]["stream"] is True
    assert response.content == "Resposta"
    assert response.tool_calls == [
        {"id": "call_1", "name": "emit", "arguments": '{"a":1}'}
    ]
    assert response.finish_reason == "tool_calls"
    assert response.usage == {"total_tokens": 9}
    texts = [
        item.get("text") for item in response.reasoning_details or []
    ]
    assert texts == ["detalhe", "pensa"]
    assert stream.closed is True

    types = [event["type"] for event in live]
    assert types[0] == "start" and live[0]["model"] == "vendor/model"
    assert "thinking" in types and "text" in types and "tool_call" in types
    thinking = "".join(e.get("delta", "") for e in live if e["type"] == "thinking")
    assert thinking == "detalhepensa"
    visible = "".join(e.get("delta", "") for e in live if e["type"] == "text")
    assert visible == "Resposta"
    args = "".join(
        e.get("arguments_delta", "") for e in live if e["type"] == "tool_call"
    )
    assert args == '{"a":1}'


def test_provider_stream_cancel_raises_and_closes() -> None:
    state = {"cancelled": False}

    def chunks():
        yield _chunk({"content": "par"})
        state["cancelled"] = True
        yield _chunk({"content": "te"})

    stream = _FakeStream(chunks())
    provider = OpenAICompatibleLLM(_StreamClient(stream=stream), "vendor/model")
    scope = StreamScope(
        run_id="r1",
        emit_live=lambda _event: None,
        is_cancelled=lambda: state["cancelled"],
    )
    scope.begin_call("scope")

    with activate_stream(scope):
        with pytest.raises(RunCancelled):
            provider.chat([{"role": "user", "content": "oi"}])

    assert stream.closed is True


def test_provider_stream_maps_create_error() -> None:
    error = Exception("limite")
    error.status_code = 429
    provider = OpenAICompatibleLLM(_StreamClient(error=error), "vendor/model")
    scope = StreamScope(run_id="r1", emit_live=lambda _event: None)
    with activate_stream(scope):
        with pytest.raises(ProviderRateLimitError):
            provider.chat([{"role": "user", "content": "oi"}])


def test_live_thinking_gated_while_text_still_emitted() -> None:
    live: list[dict] = []
    scope = StreamScope(run_id="r1", emit_live=live.append, show_thinking=False)
    scope.begin_call("plan")
    scope.live("thinking", {"delta": "oculto"})
    scope.live("text", {"delta": "visível"})
    assert [event["type"] for event in live] == ["text"]


def test_backoff_wait_is_cancel_aware() -> None:
    state = {"cancelled": False}
    delays: list[float] = []

    def sleep(delay):
        delays.append(delay)
        state["cancelled"] = True

    class _Boom:
        def __init__(self):
            self.calls = 0

        def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
            self.calls += 1
            raise ProviderRateLimitError("429")

    inner = _Boom()
    backoff = ProviderBackoff(inner, sleep=sleep)
    scope = StreamScope(
        run_id="r1",
        is_cancelled=lambda: state["cancelled"],
    )
    with activate_stream(scope):
        with pytest.raises(RunCancelled):
            backoff.chat([{"role": "user", "content": "oi"}])

    assert inner.calls == 1
    assert delays == [0.2]


def test_backoff_stops_before_call_when_cancelled() -> None:
    class _Never:
        def __init__(self):
            self.calls = 0

        def chat(self, *args, **kwargs):
            self.calls += 1
            return LLMResponse(content="x")

    inner = _Never()
    backoff = ProviderBackoff(inner, sleep=lambda _d: None)
    scope = StreamScope(run_id="r1", is_cancelled=lambda: True)
    with activate_stream(scope):
        with pytest.raises(RunCancelled):
            backoff.chat([{"role": "user", "content": "oi"}])
    assert inner.calls == 0
    assert backoff.sleeps == []


class _NullSearch:
    def __init__(self):
        self.trace = None

    def search_web(self, query, max_results=5):
        return []


def _integration_chunks():
    return [
        _chunk({"reasoning": "rascunho"}),
        _chunk({"content": "Resposta "}),
        _chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_1",
                        "function": {"name": "emit", "arguments": '{"x": '},
                    }
                ]
            }
        ),
        _chunk({"content": "final"}),
        _chunk(
            {
                "tool_calls": [
                    {"index": 0, "function": {"arguments": "1}"}}
                ]
            }
        ),
        _chunk({}, finish_reason="tool_calls", usage={"total_tokens": 12}),
    ]


@pytest.mark.parametrize(
    "show_thinking,store_reasoning",
    [(True, False), (False, True), (False, False), (True, True)],
)
def test_pipeline_live_thinking_and_persistence_are_independent(
    tmp_path, show_thinking, store_reasoning
) -> None:
    settings = Settings(
        _env_file=None,
        llm_model="vendor/model",
        show_thinking=show_thinking,
        store_reasoning=store_reasoning,
        daily_llm_call_limit=45,
        requests_per_minute=60,
    )
    client = _StreamClient(stream=_FakeStream(_integration_chunks()))
    runner = PipelineRunner(
        settings=settings,
        data_root=tmp_path / "data",
        llm_factory=lambda stage: OpenAICompatibleLLM(client, "vendor/model"),
        search_provider=_NullSearch(),
    )
    run_id = "20260101-000000-abcdef12"
    run_dir = ensure_run_folder(tmp_path / "data", run_id)
    emitted: list[dict] = []
    persisted: list[tuple[str, str, str, dict]] = []
    ctx = RunContext(
        run_id=run_id,
        run_dir=run_dir,
        settings=settings,
        topic="tema",
        style="blog",
        mode="parallel",
        stream_emit=emitted.append,
        record_event=lambda kind, stage, state, payload: persisted.append(
            (kind, stage, state, payload)
        ),
    )

    def _dispatch(context, stage, trace):
        if stage == "scope":
            agent = BaseAgent(
                stage="scope",
                settings=context.settings,
                llm=runner.llm["scope"],
                trace=trace,
            )
            agent.chat([{"role": "user", "content": "oi"}])
        return True

    runner._dispatch = _dispatch  # type: ignore[method-assign]
    runner.execute(ctx)

    thinking = "".join(e.get("delta", "") for e in emitted if e["type"] == "thinking")
    assert thinking == ("rascunho" if show_thinking else "")
    text = "".join(e.get("delta", "") for e in emitted if e["type"] == "text")
    assert text == "Resposta final"
    tool_events = [e for e in emitted if e["type"] == "tool_call"]
    assert "".join(e.get("name_delta", "") for e in tool_events) == "emit"
    assert "".join(e.get("arguments_delta", "") for e in tool_events) == '{"x": 1}'

    lines = (run_dir / "responses.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    saved = json.loads(lines[0])
    assert saved["content"] == "Resposta final"
    assert saved["tool_calls"][0]["name"] == "emit"
    if store_reasoning:
        assert saved["reasoning"] == "rascunho"
        assert saved["reasoning_details"]
    else:
        assert "reasoning" not in saved
        assert "reasoning_details" not in saved

    assert len(persisted) == 1
    kind, stage, state, payload = persisted[0]
    assert (kind, stage, state) == ("llm_response", "scope", "done")
    assert payload["content"] == "Resposta final"
    assert ("reasoning" in payload) is store_reasoning


def test_pipeline_run_cancelled_marks_context(tmp_path) -> None:
    settings = Settings(_env_file=None)
    runner = PipelineRunner(
        settings=settings,
        data_root=tmp_path / "data",
        llm_factory=lambda stage: object(),
        search_provider=_NullSearch(),
    )
    run_id = "20260101-000000-abcdef12"
    run_dir = ensure_run_folder(tmp_path / "data", run_id)
    progress: list[tuple[str, str]] = []

    def _progress(stage, state, message, counters):
        progress.append((stage, state))

    ctx = RunContext(
        run_id=run_id,
        run_dir=run_dir,
        settings=settings,
        topic="tema",
        style="blog",
        mode="parallel",
        progress=_progress,
    )

    def _dispatch(context, stage, trace):
        if stage == "plan":
            raise RunCancelled()
        return True

    runner._dispatch = _dispatch  # type: ignore[method-assign]
    runner.execute(ctx)

    assert ctx.cancelled is True
    assert ("plan", "running") in progress
    assert ("plan", "done") not in progress
    assert all(state != "failed" for _stage, state in progress)


def test_provider_stream_without_finish_reason_is_incomplete_and_closed() -> None:
    from services.budget import ProviderOverloadError

    stream = _FakeStream([_chunk({"content": "parte"})])
    provider = OpenAICompatibleLLM(_StreamClient(stream=stream), "vendor/model")
    scope = StreamScope(run_id="r1", emit_live=lambda _event: None)
    with activate_stream(scope):
        with pytest.raises(ProviderOverloadError):
            provider.chat([{"role": "user", "content": "oi"}])
    assert stream.closed is True


def test_researcher_fanout_workers_see_active_stream_scope() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from app.agents.researcher import ResearcherAgent

    seen: list[StreamScope | None] = []

    class _Search:
        def search_web(self, query, max_results=5):
            seen.append(current_stream())
            return []

    agent = ResearcherAgent.__new__(ResearcherAgent)
    agent._executor = ThreadPoolExecutor(max_workers=2)
    agent.search = _Search()
    agent.registry = None
    agent._fetcher = None
    agent.queries_per_round = 2
    scope = StreamScope(run_id="r1")
    try:
        with activate_stream(scope):
            assert agent._gather(["a", "b"], set()) == ("", [])
    finally:
        agent._executor.shutdown(wait=True)
    assert len(seen) == 2
    assert all(item is scope for item in seen)


def test_writer_and_polish_stream_live_deltas(tmp_path) -> None:
    from app.agents.polish import PolishAgent
    from app.agents.writer import WriterAgent
    from app.models.schemas import EmitPlan, Outline, OutlineSection
    from core.trace import TraceWriter

    chunks = [
        _chunk({"content": "## Secao"}),
        _chunk({"content": "\n\nTexto com [S1]."}),
        _chunk({}, finish_reason="stop", usage={"total_tokens": 7}),
    ]
    client = _StreamClient(stream=_FakeStream(chunks))
    provider = OpenAICompatibleLLM(client, "vendor/model", reasoning_style="none")
    settings = Settings(_env_file=None)
    section = OutlineSection(title="Secao", subquestions=["q?"])
    plan = EmitPlan(
        objective="o",
        success_criteria=["c"],
        outline=Outline(sections=[section]),
    )
    notes = [{
        "source_id": "S1",
        "sub_question": "q?",
        "evidence": "e",
        "why_relevant": "w",
        "round": 1,
    }]
    live: list[dict] = []
    scope = StreamScope(run_id="r1", emit_live=live.append, show_thinking=False)
    with TraceWriter(tmp_path / "trace.json") as trace:
        with activate_stream(scope):
            writer = WriterAgent(
                stage="write",
                settings=settings,
                llm=provider,
                trace=trace,
                cache=None,
                plan=plan,
                notes=notes,
                style_preset="blog",
            )
            writer.run()
            polish = PolishAgent(
                stage="polish",
                settings=settings,
                llm=provider,
                trace=trace,
                cache=None,
                sections=writer.sections,
                style_preset="blog",
            )
            polish.run()

    write_text = "".join(
        event["delta"]
        for event in live
        if event["stage"] == "write" and event["type"] == "text"
    )
    assert write_text == "## Secao\n\nTexto com [S1]."
    polish_calls = {
        event["call_id"]
        for event in live
        if event["stage"] == "polish" and event["type"] == "text"
    }
    assert len(polish_calls) == 2  # dedupe + summary both streamed live
    assert all(call["stream"] is True for call in client.calls)


def test_pipeline_emits_live_counters_when_calls_are_charged(tmp_path) -> None:
    class _EmptyLLM:
        def chat(
            self,
            messages,
            tools=None,
            tool_choice=None,
            reasoning=False,
            parallel_tool_calls=None,
        ):
            return LLMResponse(
                content="",
                tool_calls=None,
                reasoning_details=None,
                usage={},
                finish_reason="stop",
            )

    settings = Settings(_env_file=None, requests_per_minute=60)
    runner = PipelineRunner(
        settings=settings,
        data_root=tmp_path / "data",
        llm_factory=lambda stage: _EmptyLLM(),
        search_provider=_NullSearch(),
    )
    run_id = "20260101-000000-abcdef12"
    run_dir = ensure_run_folder(tmp_path / "data", run_id)
    counters_seen: list[tuple[str, int]] = []
    progress: list[tuple[str, str]] = []
    ctx = RunContext(
        run_id=run_id,
        run_dir=run_dir,
        settings=settings,
        topic="tema",
        style="blog",
        mode="parallel",
        progress=lambda stage, state, message, counters: progress.append(
            (stage, state)
        ),
        counters_emit=lambda stage, counters: counters_seen.append(
            (stage, counters["calls"])
        ),
    )

    def _dispatch(context, stage, trace):
        if stage == "scope":
            agent = BaseAgent(
                stage="scope",
                settings=context.settings,
                llm=runner.llm["scope"],
                trace=trace,
            )
            agent.chat([{"role": "user", "content": "um"}])
            # The update lands DURING the stage, before its "done" transition.
            assert counters_seen[-1] == ("scope", 1)
            assert ("scope", "done") not in progress
            agent.chat([{"role": "user", "content": "dois"}])
            assert counters_seen[-1] == ("scope", 2)
            assert ("scope", "done") not in progress
        return True

    runner._dispatch = _dispatch  # type: ignore[method-assign]
    runner.execute(ctx)

    assert counters_seen == [("scope", 1), ("scope", 2)]
    assert ("scope", "done") in progress
    assert runner._guard._on_change is None  # per-execute hook is cleaned up
