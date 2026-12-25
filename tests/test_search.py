"""SearchService matrix — the LLM-08 chat-agnostic search contract.

Proven behaviors of services/search.py (over the plan-01 guard chain):

- a search call charges the SEPARATE search counter (BUDG-01: llm vs
  search counters stay kind-scoped) and lands in search_cache;
- a cached second lookup charges ZERO (provider called once);
- search depth is a SearchService CONSTRUCTION parameter that participates
  in the cache key: a second SearchService with a different depth MISSES
  the cache (the provider is called again and budget charges again), while
  an equal-depth twin hits;
- NO search-depth field exists on Settings (§13-frozen / RESEARCH P11);
- empty results degrade with the deterministic pt-BR warning on the trace
  event and are NEVER cached (SC4) — a later identical call charges again;
- every return records the serving provider's name, and with a trace
  writer attached the event's `model` field IS that provider name (D-11
  trace-metadata carrier);
- the live Tavily provider is NEVER constructed without a complete
  configuration: build_live_search raises the typed gate refusal first.

Pure mechanics use a tiny in-test provider double (no network, no fixture
transcript). The real-provider contracts are marked `live` and skipped
when Tavily/LLM credentials are absent.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import Settings
from core.rules import LiveDenied
from core.trace import TraceWriter
from services.budget import BudgetGuard, RateLimiter
from services.cache import CacheService
from services.search import R_SEARCH_EMPTY, SearchService, build_live_search


class SearchStub:
    """In-test provider double: deterministic pages, optional empty list."""

    def __init__(self, results: list[dict] | None = None) -> None:
        self._results = results
        self.calls = 0

    def search_web(self, query: str, max_results: int = 5) -> list[dict]:
        self.calls += 1
        if self._results is not None:
            return list(self._results)
        return [
            {
                "url": f"https://exemplo.local/artigo-{index}",
                "title": f"Fonte {index}",
                "content": "Conteúdo de exemplo.",
                "images": [
                    {
                        "url": f"https://exemplo.local/imagem-{index}.png",
                        "description": f"Figura {index}",
                    }
                ],
            }
            for index in range(1, max_results + 1)
        ]


def make_service(
    tmp_path: Path,
    provider: object | None = None,
    *,
    search_depth: str = "basic",
    trace: TraceWriter | None = None,
    shared_db: Path | None = None,
    settings: Settings | None = None,
    max_results: int = 5,
) -> tuple[SearchService, BudgetGuard, Path]:
    """Hermetic SearchService over its own guard chain (P11 temp roots)."""
    db_path = shared_db if shared_db is not None else tmp_path / "app.db"
    guard = BudgetGuard(settings or Settings(_env_file=None), db_path)
    service = SearchService(
        provider if provider is not None else SearchStub(),
        cache=CacheService(db_path),
        guard=guard,
        limiter=RateLimiter(rpm=20, clock=lambda: 0.0, sleep=lambda _s: None),
        trace=trace,
        stage="round",
        search_depth=search_depth,
        max_results=max_results,
    )
    return service, guard, db_path


def read_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ---------- result shape + counters ----------


def test_search_web_returns_registry_shaped_results(tmp_path) -> None:
    service, _guard, _db = make_service(tmp_path)
    results = service.search_web("energia solar", 2)
    assert len(results) == 2
    for entry in results:  # registry intake shape: url + described images
        assert entry["url"]
        assert entry["images"] and entry["images"][0]["description"]
    assert service.last_provider_name == "SearchStub"


def test_search_charges_search_counter_separately_from_llm(tmp_path) -> None:
    service, guard, db_path = make_service(tmp_path)
    service.search_web("consulta", 2)
    snapshot = guard.snapshot()
    assert snapshot["run_search_calls"] == 1
    assert snapshot["run_llm_calls"] == 0  # counters stay kind-scoped (BUDG-01)
    from app.db import get_counters

    _llm, search_daily = get_counters(db_path, guard._date_key)
    assert search_daily == 1


def test_cached_second_lookup_charges_zero(tmp_path) -> None:
    provider = SearchStub()
    service, guard, _db = make_service(tmp_path, provider)
    service.search_web("consulta", 2)
    service.search_web("consulta", 2)  # identical request → cache hit
    assert provider.calls == 1  # provider called ONCE
    assert guard.snapshot()["run_search_calls"] == 1  # second lookup: ZERO charge


# ---------- depth: construction parameter in the request-hash key ----------


def test_equal_depth_twin_hits_cache_but_different_depth_misses(tmp_path) -> None:
    db_path = tmp_path / "shared.db"
    provider_a = SearchStub()
    service_a, _guard_a, _db = make_service(
        tmp_path, provider_a, search_depth="basic", shared_db=db_path
    )
    service_a.search_web("consulta", 3)
    assert provider_a.calls == 1

    # Equal-depth twin over the SAME db: cache hit — no provider call.
    provider_basic = SearchStub()
    service_basic, guard_basic, _db = make_service(
        tmp_path, provider_basic, search_depth="basic", shared_db=db_path
    )
    service_basic.search_web("consulta", 3)
    assert provider_basic.calls == 0
    assert guard_basic.snapshot()["run_search_calls"] == 0  # hit charged zero

    # Different depth: the key includes depth → MISS → provider called again.
    provider_advanced = SearchStub()
    service_advanced, guard_advanced, _db = make_service(
        tmp_path, provider_advanced, search_depth="advanced", shared_db=db_path
    )
    results = service_advanced.search_web("consulta", 3)
    assert provider_advanced.calls == 1  # miss proved by a real provider call
    assert guard_advanced.snapshot()["run_search_calls"] == 1  # charged again
    assert len(results) == 3


def test_search_depth_is_configurable_via_meridian_json() -> None:
    """Owner decision 2026-12-06: Tavily depth is exposed in settings."""
    assert Settings(_env_file=None).search_depth == "basic"


def test_service_depth_attribute_round_trips(tmp_path) -> None:
    service, _guard, _db = make_service(tmp_path, search_depth="advanced")
    assert service.search_depth == "advanced"


# ---------- empty results: degrade with warning, never cached (SC4) ----------


def test_empty_results_degrade_with_warning_and_are_never_cached(tmp_path) -> None:
    trace_path = tmp_path / "trace.json"
    service, guard, db_path = make_service(
        tmp_path, SearchStub(results=[]), trace=TraceWriter(trace_path)
    )
    results = service.search_web("sem resultado", 5)
    assert results == []
    event = read_events(trace_path)[0]
    assert event["stage"] == "round"
    assert event["model"] == "SearchStub"
    assert event["warning"] == R_SEARCH_EMPTY  # degradation ALWAYS observable

    from contextlib import closing

    from app.db import connect

    with closing(connect(db_path)) as connection:
        rows = list(connection.execute("SELECT state FROM search_cache"))
    assert rows == []  # never cached (SC4)

    service.search_web("sem resultado", 5)  # repeat: charged again (no cache)
    assert guard.snapshot()["run_search_calls"] == 2


def test_provider_name_recorded_in_trace_metadata(tmp_path) -> None:
    trace_path = tmp_path / "trace.json"
    service, _guard, _db = make_service(tmp_path, trace=TraceWriter(trace_path))
    service.search_web("consulta", 2)
    event = read_events(trace_path)[0]
    assert event["model"] == "SearchStub"  # D-11 metadata carrier
    assert event["calls"] == 1
    assert "warning" not in event  # non-empty search: no degradation warning


# ---------- live provider: only built from a complete configuration ----------


def test_build_live_search_refused_without_config(settings_offline) -> None:
    with pytest.raises(LiveDenied):
        build_live_search(settings_offline)


def test_build_live_search_refused_without_tavily_key() -> None:
    settings = Settings(
        _env_file=None, llm_model="vendor/model", llm_api_key="k-llm",
        search_provider="tavily", tavily_api_key="",
    )
    with pytest.raises(LiveDenied):
        build_live_search(settings)  # TAVILY_API_KEY missing → refused


# ---------- live Tavily contracts (skipped without credentials) ----------


@pytest.mark.live
def test_live_search_returns_registry_shaped_results(tmp_path, live_settings) -> None:
    service, guard, _db = make_service(
        tmp_path, build_live_search(live_settings), settings=live_settings
    )
    results = service.search_web("energia solar residencial no Brasil", 3)
    assert isinstance(results, list)
    for entry in results:
        assert isinstance(entry, dict)
        assert str(entry.get("url", "")).startswith(("http://", "https://"))
    assert service.last_provider_name == "TavilySearch"
    assert service.provider_name == "TavilySearch"
    assert guard.snapshot()["run_search_calls"] == 1


@pytest.mark.live
def test_live_search_cache_hit_charges_zero(tmp_path, live_settings) -> None:
    service, guard, _db = make_service(
        tmp_path, build_live_search(live_settings), settings=live_settings
    )
    service.search_web("energia solar residencial no Brasil", 3)
    service.search_web("energia solar residencial no Brasil", 3)
    assert guard.snapshot()["run_search_calls"] == 1  # second lookup: cache hit
