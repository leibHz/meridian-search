"""SearXNG provider contracts (spec §5)."""

from __future__ import annotations

import pytest

from app.config import Settings
from core.rules import LiveDenied
from services.budget import ProviderError
from services.search import build_search
from services.search_searxng import SearxngSearch


PAYLOAD = {
    "results": [
        {"url": "https://exemplo.local/a", "title": "Fonte A", "content": "trecho A"},
        {"url": "https://exemplo.local/b", "title": "Fonte B", "content": "trecho B"},
    ]
}


def test_results_map_in_order():
    urls = []

    def fetcher(url):
        urls.append(url)
        return PAYLOAD

    provider = SearxngSearch("http://127.0.0.1:8888", fetcher=fetcher)
    results = provider.search_web("energia solar", 2)
    assert [r["url"] for r in results] == ["https://exemplo.local/a", "https://exemplo.local/b"]
    assert results[0]["title"] == "Fonte A"
    assert results[0]["content"] == "trecho A"
    assert urls[0].startswith("http://127.0.0.1:8888/search?")
    assert "format=json" in urls[0]
    assert "energia+solar" in urls[0]


def test_http_error_is_typed_provider_error():
    def fetcher(url):
        raise OSError("connection refused")

    provider = SearxngSearch("http://127.0.0.1:8888", fetcher=fetcher)
    with pytest.raises(ProviderError):
        provider.search_web("consulta", 2)


def test_invalid_payload_is_typed_provider_error():
    provider = SearxngSearch("http://x", fetcher=lambda url: {"unexpected": 1})
    with pytest.raises(ProviderError):
        provider.search_web("consulta", 2)


def test_factory_refuses_missing_base_url():
    settings = Settings(
        _env_file=None, llm_model="a/b", llm_api_key="k",
        search_provider="searxng", searxng_base_url="",
    )
    with pytest.raises(LiveDenied):
        build_search(settings)
