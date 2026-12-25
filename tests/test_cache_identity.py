"""Cache identity and reasoning persistence (review findings)."""

from __future__ import annotations

from app.config import Settings
from core.providers import LLMResponse
from services.budget import BudgetGuard, RateLimiter, wrap
from services.cache import CacheService
from services.search import SearchService
from services.search_duckduckgo import DuckDuckGoSearch
from test_search import SearchStub, make_service


class _DDGClient:
    def __init__(self):
        self.calls = 0

    def text(self, query, max_results=5, backend="duckduckgo"):
        self.calls += 1
        return [
            {"title": f"DDG {i}", "href": f"https://ddg.local/{i}", "body": "x"}
            for i in range(1, max_results + 1)
        ]


def test_search_cache_is_namespaced_by_provider(tmp_path):
    db = tmp_path / "app.db"
    stub = SearchStub()
    first, _guard, _db = make_service(tmp_path, stub, shared_db=db)
    first.search_web("consulta", 2)
    assert stub.calls == 1

    client = _DDGClient()
    second, _guard2, _db = make_service(
        tmp_path, DuckDuckGoSearch(client=client), shared_db=db
    )
    second.search_web("consulta", 2)  # different provider: MUST miss
    assert client.calls == 1

    client_twin = _DDGClient()
    third, _guard3, _db = make_service(
        tmp_path, DuckDuckGoSearch(client=client_twin), shared_db=db
    )
    third.search_web("consulta", 2)  # same provider: cache hit
    assert client_twin.calls == 0


def test_search_max_results_setting_caps_provider_calls(tmp_path):
    provider = SearchStub()
    service, _guard, _db = make_service(tmp_path, provider, max_results=2)
    results = service.search_web("consulta", 5)
    assert len(results) == 2


def test_store_reasoning_false_strips_cached_reasoning(tmp_path):
    db = tmp_path / "app.db"

    class ReasoningLLM:
        def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
            return LLMResponse(
                content="resposta",
                tool_calls=None,
                reasoning_details=[{"type": "reasoning.text", "text": "segredo"}],
                usage={},
                finish_reason="stop",
            )

    def build():
        return wrap(
            ReasoningLLM(),
            CacheService(db),
            RateLimiter(rpm=20, clock=lambda: 0.0, sleep=lambda _s: None),
            BudgetGuard(Settings(_env_file=None), db),
            stage="plan",
            model="a/b",
            store_reasoning=False,
        )

    response = build().chat([{"role": "user", "content": "oi"}])
    assert response.reasoning_details is None  # stripped before any persistence
    cached = build().chat([{"role": "user", "content": "oi"}])
    assert cached.content == "resposta"
    assert cached.reasoning_details is None
