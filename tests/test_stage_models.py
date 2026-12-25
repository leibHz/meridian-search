"""Per-stage LLM construction: model, endpoint and cache identity (spec §3)."""

from __future__ import annotations

from app.config import Settings
from app.pipeline import PipelineRunner
from core.providers import LLMResponse
from services.live import build_live_llm


class _RecordingClient:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _settings(**overrides):
    base = dict(
        _env_file=None,
        research_model="v/strong",
        writing_model="v/cheap",
        llm_base_url="https://shared",
        llm_api_key="shared-key",
        search_provider="duckduckgo",
        stage_endpoints={
            "research": {"base_url": "https://shared", "api_key": "shared-key"},
            "writing": {"base_url": "http://local", "api_key": "local-key"},
            "write": {"base_url": "http://local", "api_key": "local-key"},
        },
    )
    base.update(overrides)
    return Settings(**base)


def test_build_live_llm_uses_stage_model_and_endpoint(monkeypatch):
    clients = []

    def factory(**kwargs):
        client = _RecordingClient(**kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr("openai.OpenAI", factory)
    settings = _settings()

    plan = build_live_llm(settings, stage="plan")
    write = build_live_llm(settings, stage="write")

    assert plan._model == "v/strong"
    assert write._model == "v/cheap"
    assert clients[0].kwargs["base_url"] == "https://shared"
    assert clients[0].kwargs["api_key"] == "shared-key"
    assert clients[1].kwargs["base_url"] == "http://local"
    assert clients[1].kwargs["api_key"] == "local-key"


class _NullLLM:
    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        return LLMResponse(content="", tool_calls=None, reasoning_details=None, usage={}, finish_reason="stop")


class _NullSearch:
    def search_web(self, query, max_results=5):
        return []


def test_budget_partial_warning_names_the_real_cause(tmp_path):
    import json

    from app.pipeline import RunContext
    from core.trace import TraceWriter, ensure_run_folder
    from services.budget import ProviderBackoffExhausted, ProviderRateLimitError

    settings = _settings()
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
    cause = ProviderRateLimitError("429: free-tier rate limit")
    error = ProviderBackoffExhausted("Provedor sobrecarregado", cause=cause, attempts=11)
    with TraceWriter(run_dir / "trace.json") as trace:
        runner._record_budget_partial(ctx, trace, "plan", error)
    event = json.loads((run_dir / "trace.json").read_text(encoding="utf-8").splitlines()[0])
    assert "free-tier rate limit" in event["warning"]
    assert "causa" in event["warning"]


def test_pipeline_cache_identity_uses_per_stage_model(tmp_path):
    settings = _settings()
    runner = PipelineRunner(
        settings=settings,
        data_root=tmp_path / "data",
        llm_factory=lambda stage: _NullLLM(),
        search_provider=_NullSearch(),
    )
    assert runner.llm["plan"]._model == "v/strong@https://shared"
    assert runner.llm["write"]._model == "v/cheap@http://local"
