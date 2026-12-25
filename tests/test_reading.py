"""Guarded real page fetch: SSRF gate, DATA fence, per-run cache + fallback."""

from __future__ import annotations

import pytest

from app.agents.researcher import ResearcherAgent
from app.config import Settings
from app.models.source import SourceRegistry
from services.reading import (
    DEFAULT_MAX_TEXT_CHARS,
    DATA_CLOSE,
    DATA_OPEN,
    IGNORE_INSTRUCTIONS_CLAUSE,
    PageReader,
    read_url,
)

SETTINGS = Settings(_env_file=None)


class _Search:
    def __init__(self, results):
        self.results = results
        self.queries = []

    def search_web(self, query, max_results=3):
        self.queries.append(query)
        return list(self.results)


class _Trace:
    def __init__(self):
        self.events = []

    def emit(self, *args, **kwargs):
        self.events.append((args, kwargs))


def _researcher(tmp_path, results, **kwargs):
    registry = SourceRegistry(tmp_path)
    return ResearcherAgent(
        stage="round",
        settings=SETTINGS,
        llm=None,
        trace=_Trace(),
        search=_Search(results),
        registry=registry,
        **kwargs,
    )


def test_read_url_fences_and_caps_long_page_text() -> None:
    raw = "<html><body>" + ("A" * 500) + "<script>evil()</script></body></html>"
    page = read_url(
        "https://example.org/page",
        fetcher=lambda _url: raw,
        max_text_chars=100,
    )
    assert page.ok is True
    assert page.text.startswith(IGNORE_INSTRUCTIONS_CLAUSE)
    assert DATA_OPEN in page.text and page.text.endswith(DATA_CLOSE)
    assert "[texto truncado]" in page.text
    assert "evil()" not in page.text
    assert len(page.text) < len(raw)


def test_read_url_refuses_private_url_before_fetcher() -> None:
    called = []

    def fetcher(url):
        called.append(url)
        return "conteúdo"

    for url in ("http://127.0.0.1/private", "http://169.254.169.254/latest", "file:///etc/passwd"):
        page = read_url(url, fetcher=fetcher)
        assert page.ok is False and page.refused is True
        assert "SSRF" in (page.warning or "")
    assert called == []


def test_page_reader_caches_success_and_never_caches_failures() -> None:
    calls = []
    outcomes = iter(["conteúdo da página", RuntimeError("rede caiu"), "conteúdo final"])

    def fetcher(url):
        calls.append(url)
        value = next(outcomes)
        if isinstance(value, Exception):
            raise value
        return value

    reader = PageReader(fetcher=fetcher, cache_limit=2)
    first = reader.read("https://example.org/a")
    second = reader.read("https://example.org/a")
    assert first.ok is True and second is first
    assert calls == ["https://example.org/a"]

    failed = reader.read("https://example.org/b")
    assert failed.ok is False
    assert calls == ["https://example.org/a", "https://example.org/b"]
    # Failures are not cached: a later successful retry is fetched again.
    retried = reader.read("https://example.org/b")
    assert retried.ok is True
    assert len(calls) == 3


def test_researcher_uses_real_page_fetch_not_search_snippet(tmp_path, monkeypatch) -> None:
    fetched = []

    def fake_fetch(url, *, timeout=15, max_bytes=262_144):
        fetched.append((url, timeout, max_bytes))
        return "<html><body><h1>Título</h1><p>LIVE FULL PAGE CONTENT</p></body></html>"

    monkeypatch.setattr("services.reading.fetch_public_text", fake_fetch)
    agent = _researcher(
        tmp_path,
        [
            {
                "url": "https://example.org/page",
                "title": "Página",
                "content": "snippet da busca apenas",
            }
        ],
    )

    evidence, warnings = agent._gather(["consulta"], set())

    assert warnings == []
    assert fetched and fetched[0][0] == "https://example.org/page"
    assert "LIVE FULL PAGE CONTENT" in evidence
    assert "snippet da busca apenas" not in evidence
    assert IGNORE_INSTRUCTIONS_CLAUSE in evidence
    assert DATA_OPEN in evidence and DATA_CLOSE in evidence
    assert agent.registry.lookup("S1").content == "snippet da busca apenas"


def test_researcher_falls_back_to_registry_content_when_live_fetch_fails(
    tmp_path, monkeypatch
) -> None:
    def boom(url, *, timeout=15, max_bytes=262_144):
        raise OSError("site indisponível")

    monkeypatch.setattr("services.reading.fetch_public_text", boom)
    agent = _researcher(
        tmp_path,
        [
            {
                "url": "https://example.org/offline",
                "title": "Offline",
                "content": "conteúdo registrado da busca",
            }
        ],
    )

    evidence, warnings = agent._gather(["consulta"], set())

    assert "conteúdo registrado da busca" in evidence
    assert IGNORE_INSTRUCTIONS_CLAUSE in evidence
    assert any("leitura ao vivo falhou" in warning for warning in warnings)
    assert len(evidence) < 6000


def test_researcher_never_falls_back_for_ssrf_refused_url(tmp_path, monkeypatch) -> None:
    def should_not_fetch(*args, **kwargs):
        raise AssertionError("fetch não deveria rodar para URL privada")

    monkeypatch.setattr("services.reading.fetch_public_text", should_not_fetch)
    agent = _researcher(
        tmp_path,
        [
            {
                "url": "http://127.0.0.1/secret",
                "title": "Privada",
                "content": "conteúdo registrado que também não deve entrar",
            }
        ],
    )

    evidence, warnings = agent._gather(["consulta"], set())

    assert evidence == ""
    assert any("SSRF" in warning for warning in warnings)
    assert all("conteúdo registrado" not in warning for warning in warnings)


def test_researcher_reuses_page_cache_across_rounds(tmp_path, monkeypatch) -> None:
    calls = []

    def fake_fetch(url, *, timeout=15, max_bytes=262_144):
        calls.append(url)
        return "conteúdo real da página"

    monkeypatch.setattr("services.reading.fetch_public_text", fake_fetch)
    agent = _researcher(
        tmp_path,
        [
            {
                "url": "https://example.org/page",
                "title": "Página",
                "content": "snippet",
            }
        ],
    )

    first_page, _first_warning = agent._read_page("https://example.org/page")
    second_page, second_warning = agent._read_page("https://example.org/page")

    assert first_page.ok is True
    assert second_page is first_page
    assert second_warning is None
    assert calls == ["https://example.org/page"]
    assert DEFAULT_MAX_TEXT_CHARS == 6000
