"""Search provider factory + keyless DuckDuckGo default (spec §5)."""

from __future__ import annotations

import pytest

from app.config import Settings
from core.rules import LiveDenied
from services.budget import ProviderError, ProviderRateLimitError
from services.search import TavilySearch, build_search
from services.search_duckduckgo import DuckDuckGoSearch


def _settings(**overrides):
    base = dict(_env_file=None, llm_model="a/b", llm_api_key="k")
    base.update(overrides)
    return Settings(**base)


def test_default_provider_is_duckduckgo():
    assert isinstance(build_search(_settings()), DuckDuckGoSearch)


def test_tavily_selected_uses_configured_depth(monkeypatch):
    settings = _settings(search_provider="tavily", tavily_api_key="k-tavily", search_depth="advanced")
    created = {}

    class _Client:
        def __init__(self, api_key):
            created["api_key"] = api_key

        def search(self, **kwargs):
            created["kwargs"] = kwargs
            return {"results": []}

    monkeypatch.setattr("tavily.TavilyClient", _Client)
    provider = build_search(settings)
    assert isinstance(provider, TavilySearch)
    provider.search_web("consulta", 2)
    assert created["api_key"] == "k-tavily"
    assert created["kwargs"]["search_depth"] == "advanced"


class _DDGClient:
    def text(self, query, max_results=5, backend="duckduckgo"):
        return [
            {"title": f"Fonte {i}", "href": f"https://exemplo.local/{i}", "body": "trecho"}
            for i in range(1, max_results + 1)
        ]


def test_duckduckgo_maps_results_to_registry_shape():
    provider = DuckDuckGoSearch(client=_DDGClient())
    results = provider.search_web("energia solar", 2)
    assert results == [
        {"url": "https://exemplo.local/1", "title": "Fonte 1", "content": "trecho"},
        {"url": "https://exemplo.local/2", "title": "Fonte 2", "content": "trecho"},
    ]


class _RateLimitedClient:
    def text(self, query, max_results=5, backend="duckduckgo"):
        raise RuntimeError("Ratelimit exceeded")


def test_duckduckgo_failure_is_typed_and_has_no_fallback():
    provider = DuckDuckGoSearch(client=_RateLimitedClient())
    with pytest.raises(ProviderError):
        provider.search_web("energia solar", 3)


class _BoomClient:
    def text(self, query, max_results=5, backend="duckduckgo"):
        raise ValueError("unexpected")


def test_duckduckgo_rotates_to_next_keyless_backend():
    class _FlakyClient:
        def text(self, query, max_results=5, backend="duckduckgo"):
            if backend == "duckduckgo":
                raise ValueError("blocked")
            return [{"title": "Bing", "href": "https://exemplo.local/b", "body": "x"}]

    provider = DuckDuckGoSearch(client=_FlakyClient())
    results = provider.search_web("consulta", 1)
    assert provider.last_backend == "bing"
    assert results[0]["url"] == "https://exemplo.local/b"


def test_duckduckgo_unexpected_error_is_provider_error():
    provider = DuckDuckGoSearch(client=_BoomClient())
    with pytest.raises(ProviderError):
        provider.search_web("energia solar", 3)


def test_unknown_provider_is_refused():
    settings = _settings(search_provider="bing")
    with pytest.raises(LiveDenied):
        build_search(settings)


def test_tavily_search_forwards_depth():
    calls = []

    class _Client:
        def search(self, **kwargs):
            calls.append(kwargs)
            return {"results": []}

    provider = TavilySearch(_Client(), search_depth="advanced")
    provider.search_web("consulta", 3)
    assert calls[0]["search_depth"] == "advanced"
    assert calls[0]["max_results"] == 3
