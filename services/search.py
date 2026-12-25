"""SearchService — the chat-agnostic search contract over the plan-01 chain (LLM-08).

One method: `search_web(query, max_results)`. The service is built ON the
plan-01 guard chain (`services.budget.wrap`): every call traverses
cache → limiter → guard.slot → backoff → inner provider, so search calls
charge the SEPARATE search counter (BUDG-01: llm_calls vs search_calls are
distinct columns), cache rows land in `search_cache` keyed by the request
hash of (query, max_results, depth), a cache hit charges ZERO budget, and
error/empty results are never cached (SC4 — the chain enforces all of it;
this layer adds nothing the chain cannot see).

- the inner provider is Tavily, built by `build_live_search` behind the
  `require_live` configuration check (the tavily import happens lazily
  INSIDE the granted branch). Tests inject a scripted provider instead;
- search depth is a CONSTRUCTION parameter (`search_depth="basic"`
  default, LLM-08): advanced opt-in is decided where the live provider is
  constructed at the composition root. No Settings field exists for it —
  the §13-frozen contract / RESEARCH P11 invariant forbids extending
  app/config.py — and the value participates in the search request-hash
  key (services/budget.py `_search_key_payload`), so a SearchService
  built with a different depth misses the cache by construction;
- the live fallback chain is configurable in exactly ONE place:
  `LIVE_FALLBACK_CHAIN` below;
- every return records the serving provider's name (`last_provider_name`)
  and, when a TraceWriter is attached, emits one trace event whose
  `model` field IS the provider name — the trace metadata carrier (D-11's
  fixed field set has no free-form slot; the provider identity rides the
  model field of the search event). Empty results degrade with the
  deterministic pt-BR warning carried on that same event.
"""

from __future__ import annotations

import time

from services.budget import BudgetGuard, RateLimiter, search_key_payload, wrap
from services.cache import normalize_request_key
from core.rules import LiveDenied, LiveDecision, require_live

# The live fallback chain — configurable in ONE place (LLM-08). Phase 5
# may extend the tuple; the first entry serves every query today.
LIVE_FALLBACK_CHAIN: tuple[str, ...] = ("tavily",)

# Deterministic pt-BR degradation string (fail-closed convention,
# test-locked): empty results are never cached (SC4) and the run degrades
# to continuing without this query's sources (D-10 posture).
R_SEARCH_EMPTY = "busca sem resultados — a run prossegue sem fontes desta consulta"


class SearchService:
    """Chained search facade: wrap() chain + provider-name trace metadata."""

    def __init__(
        self,
        provider: object,
        *,
        cache,
        guard: BudgetGuard,
        limiter: RateLimiter | None = None,
        trace=None,
        stage: str = "round",
        model: str = "",
        rpm: int = 20,
        clock=time.monotonic,
        sleep=time.sleep,
        search_depth: str = "basic",
        max_results: int = 5,
    ) -> None:
        self._cache = cache
        # Cache identity is provider-scoped: switching providers (or a
        # SearXNG instance) can never serve another provider's cached pages.
        namespace = getattr(provider, "cache_namespace", type(provider).__name__)
        self._model = f"{model}|{namespace}"
        self.max_results = max(int(max_results), 1)
        self._chain = wrap(
            provider,
            cache,
            limiter,
            guard,
            stage=stage,
            model=self._model,
            rpm=rpm,
            clock=clock,
            sleep=sleep,
            search_depth=search_depth,
        )
        self._clock = clock
        self._stage = stage
        self.search_depth = search_depth
        self.provider_name = type(provider).__name__
        # Trace metadata (D-11): set on every return; None until the first
        # search returns. The name is the INNER provider's class name.
        self.last_provider_name: str | None = None
        # Phase-4 live counter (APP-02): one increment per chained search.
        self.queries: int = 0
        # Attachable per-run TraceWriter (the composition root assigns it
        # in execute() — one writer per run, single-threaded per run).
        self.trace = trace

    def search_web(self, query: str, max_results: int = 5) -> list[dict]:
        """One chained search; provider name recorded on return (LLM-08).

        D-09 purity at the search boundary: the chain writes the PENDING
        row after a successful call; THIS layer owns the after-outcome
        decision — a non-empty result list IS the validated search shape,
        so it is confirmed (the exact chain key, recomputed with the same
        builder) and can serve zero-charge hits later. Empty results were
        never put (SC4) and degrade with the trace warning instead.
        """
        started = self._clock()
        max_results = min(int(max_results), self.max_results)
        results = self._chain.search_web(query, max_results)
        self.queries += 1
        if results and all(isinstance(entry, dict) for entry in results):
            key = normalize_request_key(
                model=self._model,
                stage=self._stage,
                messages=search_key_payload(query, max_results, self.search_depth),
                tool_choice=None,
                reasoning=False,
            )
            self._cache.confirm(key, results, kind="search")
        self.last_provider_name = self.provider_name
        if self.trace is not None:
            self.trace.emit(
                self._stage,
                self.provider_name,
                calls=1,
                est_tokens=0,
                duration_ms=max(int((self._clock() - started) * 1000), 0),
                warning=None if results else R_SEARCH_EMPTY,
            )
        return list(results)


class TavilySearch:
    """Live Tavily provider (Phase 5) — satisfies the SearchProvider protocol.

    Public name ON PURPOSE: the trace's provider metadata (`model` field,
    D-11) carries the class name, and the report stats classifiers
    recognize search providers by it (any `*Search` class name) — a
    private underscore name would misclassify live search events as
    researcher rounds (surfaced by the owner's live test).

    Constructed ONLY inside `build_live_search` after the configuration
    check grants. `fallback_chain` mirrors
    LIVE_FALLBACK_CHAIN (one place); with a single entry today the first
    provider serves every query.
    """

    def __init__(
        self,
        client,
        *,
        search_depth: str = "basic",
        fallback_chain: tuple[str, ...] = LIVE_FALLBACK_CHAIN,
    ) -> None:
        self._client = client
        self._search_depth = search_depth
        self.fallback_chain = tuple(fallback_chain)
        self.cache_namespace = "tavily:v2-images"

    def search_web(self, query: str, max_results: int = 5) -> list[dict]:
        """Tavily call mapped onto the SearchProvider result shape."""
        response = self._client.search(
            query=query,
            max_results=max_results,
            search_depth=self._search_depth,
            include_images=True,
            include_image_descriptions=True,
        )
        return list(response.get("results", []))


def build_live_search(settings) -> TavilySearch:
    """Legacy seam: build the Tavily provider after `require_live` grants."""
    require_live(settings)
    from tavily import TavilyClient  # noqa: PLC0415 — lazy, granted path only

    return TavilySearch(
        TavilyClient(api_key=settings.tavily_api_key),
        search_depth=getattr(settings, "search_depth", "basic"),
        fallback_chain=LIVE_FALLBACK_CHAIN,
    )


def build_search(settings):
    """Build the SELECTED search provider after `require_live` grants.

    One active provider per configuration (no silent fallback). The provider
    class is imported lazily inside its own branch so an unused provider's
    SDK is never constructed.
    """
    require_live(settings)
    provider = getattr(settings, "search_provider", "tavily") or "tavily"
    if provider == "tavily":
        return build_live_search(settings)
    if provider == "duckduckgo":
        from services.search_duckduckgo import DuckDuckGoSearch  # noqa: PLC0415

        return DuckDuckGoSearch()
    if provider == "searxng":
        from services.search_searxng import SearxngSearch  # noqa: PLC0415

        return SearxngSearch(settings.searxng_base_url)
    raise LiveDenied(LiveDecision(False, f"provedor de busca desconhecido: {provider}"))
