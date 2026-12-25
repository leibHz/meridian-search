"""Live provider contracts (RUNT-04, LLM-08): normalization + error taxonomy."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import Settings
from app.pipeline import PipelineRunner, RunContext
from core.providers import LLMResponse
from core.rules import LiveDenied, evaluate_live, require_live
from core.trace import TraceWriter, ensure_run_folder
from services.budget import (
    ProviderOverloadError,
    ProviderRateLimitError,
    ProviderRequestError,
)
from services.live import OpenAICompatibleLLM, build_live_llm, map_provider_error


class _Function:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _ToolCall:
    def __init__(self, call_id, name, arguments):
        self.id = call_id
        self.function = _Function(name, arguments)


class _Message:
    def __init__(self, content, tool_calls=None, reasoning_details=None):
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning_details = None
        self.model_extra = {"reasoning_details": reasoning_details}


class _Choice:
    def __init__(self, message, finish_reason="stop"):
        self.message = message
        self.finish_reason = finish_reason


class _Usage:
    def model_dump(self):
        return {"total_tokens": 42}


class _Response:
    def __init__(self, message, finish_reason="stop"):
        self.choices = [_Choice(message, finish_reason)]
        self.usage = _Usage()


class _Client:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []
        self.chat = self
        self.completions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response


def test_chat_normalizes_content_tools_and_reasoning() -> None:
    message = _Message(
        "<think>oculto</think>Resposta visível",
        tool_calls=[_ToolCall("call_1", "emit_plan", "{\"objective\": \"x\"}")],
        reasoning_details=[{"type": "reasoning.text", "text": "rascunho"}],
    )
    client = _Client(response=_Response(message, "tool_calls"))
    provider = OpenAICompatibleLLM(client, "vendor/model", max_tokens=8192)
    response = provider.chat(
        [{"role": "user", "content": "oi"}],
        tools=[{"type": "function", "function": {"name": "emit_plan"}}],
        tool_choice={"type": "function", "function": {"name": "emit_plan"}},
        reasoning=True,
        parallel_tool_calls=False,
    )
    assert response.content == "Resposta visível"
    assert response.tool_calls == [
        {"id": "call_1", "name": "emit_plan", "arguments": "{\"objective\": \"x\"}"}
    ]
    assert response.reasoning_details == [{"type": "reasoning.text", "text": "rascunho"}]
    assert response.usage == {"total_tokens": 42}
    assert response.finish_reason == "tool_calls"
    sent = client.calls[0]
    assert sent["extra_body"] == {"reasoning": {"enabled": True}}
    assert sent["parallel_tool_calls"] is False
    assert sent["tool_choice"]["function"]["name"] == "emit_plan"
    assert sent["max_tokens"] == 8192  # per-stage output ceiling reaches the SDK


@pytest.mark.parametrize(
    "status,expected",
    [
        (400, ProviderRequestError),
        (401, ProviderRequestError),
        (402, ProviderRequestError),
        (403, ProviderRequestError),
        (404, ProviderRequestError),
        (429, ProviderRateLimitError),
        (500, ProviderOverloadError),
        (503, ProviderOverloadError),
    ],
)
def test_map_provider_error_taxonomy(status, expected) -> None:
    error = Exception("falha")
    error.status_code = status
    mapped = map_provider_error(error)
    assert isinstance(mapped, expected)


def test_reasoning_is_not_sent_to_non_openrouter_endpoints() -> None:
    message = _Message("Resposta")
    client = _Client(response=_Response(message))
    provider = OpenAICompatibleLLM(client, "vendor/model", reasoning_style="none")
    provider.chat([{"role": "user", "content": "oi"}], reasoning=True)
    assert "extra_body" not in client.calls[0]


def test_build_live_llm_marks_nvidia_as_reasoning_unsupported() -> None:
    settings = Settings(
        _env_file=None,
        llm_model="moonshotai/kimi-k3.1-pro",
        llm_api_key="k",
        stage_endpoints={
            "research": {"base_url": "https://integrate.api.nvidia.com/v1", "api_key": "k"},
            "writing": {"base_url": "https://openrouter.ai/api/v1", "api_key": "k"},
        },
    )
    assert build_live_llm(settings, stage="plan")._reasoning_style == "none"
    assert build_live_llm(settings, stage="write")._reasoning_style == "openrouter"


def test_map_provider_error_403_names_authorization_and_keeps_detail() -> None:
    error = Exception(
        "Error code: 403 - {'status': 403, 'title': 'Forbidden', "
        "'detail': 'Authorization failed'}"
    )
    error.status_code = 403
    mapped = map_provider_error(error)
    assert isinstance(mapped, ProviderRequestError)
    assert "403" in str(mapped)
    assert "autoriza" in str(mapped).lower()
    assert "chave" in str(mapped).lower()
    assert "Authorization failed" in str(mapped)


def test_map_provider_error_unknown_is_request_error() -> None:
    assert isinstance(map_provider_error(Exception("sem status")), ProviderRequestError)


def test_chat_maps_sdk_error_to_typed_provider_error() -> None:
    error = Exception("chave inválida")
    error.status_code = 401
    provider = OpenAICompatibleLLM(_Client(error=error), "vendor/model")
    with pytest.raises(ProviderRequestError) as excinfo:
        provider.chat([{"role": "user", "content": "oi"}])
    assert "401" in str(excinfo.value)
    assert "LLM_API_KEY" in str(excinfo.value)


def test_build_live_llm_refuses_without_config() -> None:
    settings = Settings(_env_file=None, llm_model="vendor/model")  # no keys
    with pytest.raises(LiveDenied):
        build_live_llm(settings)


def test_evaluate_live_reports_first_missing_setting() -> None:
    """The refusal reason names the FIRST failed condition, in locked order."""
    base = dict(_env_file=None)
    assert "LLM_MODEL não definido" in evaluate_live(Settings(**base)).reason
    shape = evaluate_live(Settings(**base, llm_model="semformato"))
    assert not shape.allowed and "vendor/model" in shape.reason
    no_llm_key = evaluate_live(Settings(**base, llm_model="a/b"))
    assert "LLM_API_KEY" in no_llm_key.reason
    no_tavily = evaluate_live(
        Settings(**base, llm_model="a/b", llm_api_key="k", search_provider="tavily", tavily_api_key="")
    )
    assert "TAVILY_API_KEY" in no_tavily.reason
    ok = evaluate_live(
        Settings(**base, llm_model="a/b", llm_api_key="k", tavily_api_key="t")
    )
    assert ok.allowed and ok.reason == "ok"
    with pytest.raises(LiveDenied):
        require_live(Settings(**base, llm_model="a/b"))


class _NullLLM:
    """In-test double: no network, no fixture data (loop wiring only)."""

    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        return LLMResponse(
            content="", tool_calls=None, reasoning_details=None,
            usage={}, finish_reason="stop",
        )


class _NullSearch:
    def search_web(self, query, max_results=5):
        return []


def test_pipeline_records_provider_failure_and_still_exports(tmp_path) -> None:
    settings = Settings(_env_file=None)
    runner = PipelineRunner(
        settings=settings,
        data_root=tmp_path / "data",
        llm_factory=lambda stage: _NullLLM(),
        search_provider=_NullSearch(),
    )
    run_dir = ensure_run_folder(tmp_path / "data", "20260101-000000-abcdef12")
    ctx = RunContext(
        run_id="20260101-000000-abcdef12",
        run_dir=run_dir,
        settings=settings,
        topic="tema",
        style="blog",
        mode="parallel",
    )
    with TraceWriter(run_dir / "trace.json") as trace:
        def _fail(context, writer):
            raise ProviderRequestError("O modelo não foi encontrado (404).")

        runner._run_scope = _fail  # type: ignore[method-assign]
        assert runner._dispatch(ctx, "scope", trace) is False
    assert ctx.partial is not None
    assert "404" in ctx.partial.reason
    assert (run_dir / "report.html").is_file()
    assert "O modelo não foi encontrado (404)" in (run_dir / "report.html").read_text(
        encoding="utf-8"
    )
    events = [
        json.loads(line)
        for line in (run_dir / "trace.json").read_text(encoding="utf-8").splitlines()
    ]
    assert any("404" in str(event.get("warning")) for event in events)
