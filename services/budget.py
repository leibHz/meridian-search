"""Budget guard chain — the ONLY budget-charging site per provider call (D-08/D-09/D-10).

A chained call traverses, outermost → innermost:

    cache lookup  →  rate limiter  →  BudgetGuard.slot (charge on entry)
                                      →  ProviderBackoff  →  inner provider

and is built by `wrap(...)` over ANY `LLMProvider`/`SearchProvider`
implementation (in-test doubles satisfy the same ABCs, so the chain is
provable without the network; the real clients are wrapped identically at
their construction site — that is where the SDK 429/401/402/5xx error
objects get mapped onto these typed provider error classes, D-04 tiering).

Semantics locked by the plan:
- Cache hit: the CONFIRMED payload is served and ZERO budget is charged —
  that is the whole point of the cache (D-09, ROADMAP SC4).
- Charge-on-entry: one chained call = one slot = one charge, regardless of
  backoff retries inside it; a call that later fails at the provider still
  consumed its slot because provider errors are real cost (D-09).
- `max_llm_calls` / `max_search_calls` == 0 mean "per-run cap unset" (D-08);
  `daily_llm_call_limit` is ALWAYS enforced (never optional).
- Typed provider rate-limit/overload errors retry with exponential backoff
  at most 3 attempts (honoring `requests_per_minute` as the sleep floor),
  then a typed exhaustion-with-cause is raised — never crash, never retry
  forever (D-10).
- Provider errors and empty payloads propagate and are NEVER cached (SC4).
- Per-run counters live in the BudgetGuard instance (composition root
  constructs one guard per run); daily counters persist in SQLite `counters`
  keyed by date.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace as _replace
from datetime import date
from pathlib import Path

from app.db import ensure_tables, get_counters, increment_counters
from core.providers import LLMProvider, LLMResponse, SearchProvider
from services.cache import CacheService, normalize_request_key
from services.streaming import RunCancelled, current_stream

# Deterministic policy strings (pt-BR per the project string convention,
# asserted exactly by tests — never paraphrased; PT-style `_R_*` constants).
_R_DAILY = "Limite diário de chamadas LLM atingido ({limit}) — resultado parcial mantido"
_R_RUN = "Limite por execução atingido para {kind} ({cap}) — resultado parcial mantido"
_R_BACKOFF = (
    "Provedor sobrecarregado após {attempts} tentativas — resultado parcial mantido"
)

MAX_BACKOFF_ATTEMPTS = 10  # retries AFTER the first call (owner: free-tier tolerance)


# ---------- Typed provider errors (created HERE, not in core/) ----------


class ProviderError(Exception):
    """Base class for provider-side failures mapped from SDK errors (Phase 5)."""


class ProviderRateLimitError(ProviderError):
    """Provider rate-limit (429 taxonomy) — retryable per D-10."""


class ProviderOverloadError(ProviderError):
    """Provider overload (5xx taxonomy) — retryable per D-10."""


class ProviderRequestError(ProviderError):
    """Non-retryable provider failure (400/401/402/404 taxonomy).

    Carries the specific pt-BR message the owner sees (what happened and
    what to do). The pipeline records it as the run's partial reason and
    still exports the best partial result — never a crash (D-10).
    """


# ---------- Typed exhaustion (mirror of core/rules.py LiveDenied style) ----------


@dataclass(frozen=True)
class BudgetSnapshot:
    """Current counters exposed for tests and degradation diagnostics."""

    date_key: str
    run_llm_calls: int
    run_search_calls: int
    daily_llm_calls: int
    daily_search_calls: int


class BudgetExhausted(Exception):
    """Budget/rate wall reached — the typed degradation channel (D-10)."""

    def __init__(
        self,
        reason: str,
        *,
        kind: str,
        stage: str,
        snapshot: dict | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.kind = kind
        self.stage = stage
        self.snapshot = snapshot or {}


class ProviderBackoffExhausted(BudgetExhausted):
    """Backoff tried its bounded attempts and the provider remains noisy.

    Subclasses BudgetExhausted so the pipeline's single degradation catch
    (D-10: budget OR provider-exhaustion degrade to best partial) sees one
    family, while the original error rides along as `.cause`.
    """

    def __init__(
        self,
        reason: str,
        *,
        cause: BaseException,
        attempts: int,
        kind: str = "provider",
        stage: str = "",
    ) -> None:
        super().__init__(reason, kind=kind, stage=stage)
        self.cause = cause
        self.attempts = attempts


# ---------- RateLimiter (BUDG-02, P4-injectable clocks) ----------


class RateLimiter:
    """Minimum-interval gate between calls; injectable clock/sleep.

    `active=True` is the eco-mode spacing gate (60/rpm seconds between
    calls); `active=False` is the parallel-mode shape, where spacing is
    replaced by bounded concurrency (CONCURRENCY=3) and the limiter is a
    no-op. Works standalone (acquire()) or inside `wrap(...)`.
    """

    def __init__(
        self,
        rpm: int = 20,
        *,
        clock=time.monotonic,
        sleep=time.sleep,
        active: bool = True,
    ) -> None:
        self._min_interval = 60.0 / max(int(rpm), 1)
        self._clock = clock if clock is not None else time.monotonic
        self._sleep = sleep if sleep is not None else time.sleep
        self.active = bool(active)
        self._last: float = 0.0

    def acquire(self) -> None:
        """Block until at least `min_interval` elapsed since the last call."""
        if not self.active:
            return
        now = self._clock()
        wait = self._last + self._min_interval - now
        if wait > 0:
            self._sleep(wait)
        self._last = self._clock()


# ---------- ProviderBackoff (bounded exponential retry, D-10) ----------


class ProviderBackoff:
    """Retry wrapper for typed provider rate-limit/overload errors.

    Wraps any inner LLM/Search provider duck-typed object: calls that the
    inner does not implement raise `ProviderError` immediately (never
    silently). `sleeps` records the waited amounts for tests (injectable
    clock/sleep — P4: tests never sleep for real).
    """

    def __init__(
        self,
        inner: object,
        *,
        rpm: int = 20,
        clock=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        self._inner = inner
        self._rpm = max(int(rpm), 1)
        self._clock = clock if clock is not None else time.monotonic
        self._sleep = sleep if sleep is not None else time.sleep
        self.sleeps: list[float] = []  # observable for tests (fake clocks)

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        reasoning: bool = False,
        parallel_tool_calls: bool | None = None,
    ) -> LLMResponse:
        if not hasattr(self._inner, "chat"):
            raise ProviderError(
                "inner provider não aceita chat() — wrap um LLMProvider"
            )
        return self._retry(
            lambda: self._inner.chat(  # type: ignore[attr-defined]
                messages, tools, tool_choice, reasoning, parallel_tool_calls
            )
        )

    def search_web(self, query: str, max_results: int = 5) -> list[dict]:
        if not hasattr(self._inner, "search_web"):
            raise ProviderError(
                "inner provider não aceita search_web() — wrap um SearchProvider"
            )
        return self._retry(lambda: self._inner.search_web(query, max_results))  # type: ignore[attr-defined]

    def _wait(self, delay: float) -> None:
        """Cancel-aware wait; plain injected sleep outside a run scope."""
        scope = current_stream()
        if scope is None or scope.is_cancelled is None:
            self._sleep(delay)
            return
        remaining = float(delay)
        while remaining > 0:
            if scope.cancelled():
                raise RunCancelled()
            step = min(0.2, remaining)
            self._sleep(step)
            remaining -= step
        if scope.cancelled():
            raise RunCancelled()

    def _retry(self, call):
        """First call + up to 10 retries on ANY error, waiting +10 s each time.

        Free-tier endpoints fail in many shapes (429, 5xx, transient 400s,
        connection resets). The owner rule is deliberately simple: retry any
        error, wait 10 s, 20 s, ... 100 s, then degrade with the typed
        ProviderBackoffExhausted carrying the last cause.
        """
        last: BaseException | None = None
        for attempt in range(MAX_BACKOFF_ATTEMPTS + 1):
            scope = current_stream()
            if scope is not None and scope.cancelled():
                raise RunCancelled()
            try:
                return call()
            except RunCancelled:
                raise
            except Exception as error:  # noqa: BLE001 — owner rule: retry anything
                last = error
                if attempt >= MAX_BACKOFF_ATTEMPTS:
                    break
                delay = 10.0 * (attempt + 1)
                self._wait(delay)
                self.sleeps.append(delay)
        reason = _R_BACKOFF.format(attempts=MAX_BACKOFF_ATTEMPTS + 1)
        raise ProviderBackoffExhausted(
            reason, cause=last, attempts=MAX_BACKOFF_ATTEMPTS + 1
        ) from last


# ---------- BudgetGuard (charge-on-entry slot; D-08 caps) ----------


class BudgetGuard:
    """Daily (always) + per-run (0 = unset) caps with charge-on-enter slots.

    The ONLY site where a provider call consumes budget. Per-run counters
    are instance state (one guard per run, built at the composition root);
    daily counters persist in the SQLite `counters` table (D-09).
    """

    def __init__(
        self,
        settings,
        db_path: str | Path,
        *,
        on_change: Callable[[str], None] | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self.max_llm_calls = int(settings.max_llm_calls)
        self.max_search_calls = int(settings.max_search_calls)
        self.daily_llm_call_limit = int(settings.daily_llm_call_limit)
        self.requests_per_minute = int(settings.requests_per_minute)
        self._date_key = date.today().isoformat()
        self._run_llm = 0
        self._run_search = 0
        self._on_change: Callable[[str], None] | None = on_change
        ensure_tables(str(self._db_path))

    def set_on_change(
        self, callback: Callable[[str], None] | None
    ) -> Callable[[str], None] | None:
        """Install the charge-notification hook; returns the previous one.

        The pipeline uses it to publish live counter updates as soon as a
        call is charged (the chain's single budget-charging site), so the
        execution page's "calls" counter moves during a long stage instead
        of waiting for the next stage transition.
        """
        previous = self._on_change
        self._on_change = callback
        return previous

    def _notify(self, stage: str) -> None:
        callback = self._on_change
        if callback is None:
            return
        try:
            callback(stage)
        except Exception:  # noqa: BLE001 - progress reporting never breaks a call
            return

    # -- slot API (invoked by the wrap chain and, later, by BaseAgent) --

    def slot(self, stage: str, *, kind: str = "llm") -> "_BudgetSlot":
        """Return a charge-on-enter slot for `stage` (kind: "llm"/"search")."""
        return _BudgetSlot(self, stage, kind)

    def snapshot(self) -> dict:
        """Expose current counters for tests and diagnostics."""
        daily_llm, daily_search = get_counters(str(self._db_path), self._date_key)
        snap = BudgetSnapshot(
            date_key=self._date_key,
            run_llm_calls=self._run_llm,
            run_search_calls=self._run_search,
            daily_llm_calls=daily_llm,
            daily_search_calls=daily_search,
        )
        return {
            "date_key": snap.date_key,
            "run_llm_calls": snap.run_llm_calls,
            "run_search_calls": snap.run_search_calls,
            "daily_llm_calls": snap.daily_llm_calls,
            "daily_search_calls": snap.daily_search_calls,
        }

    # -- internals --

    def _charge(self, kind: str, stage: str) -> None:
        """Pre-check the caps, then charge exactly once (on entry, D-09)."""
        daily_llm, daily_search = get_counters(str(self._db_path), self._date_key)
        if kind == "llm":
            # Daily cap is ALWAYS on — zero means "no calls allowed", not unset.
            if daily_llm >= self.daily_llm_call_limit:
                raise BudgetExhausted(
                    _R_DAILY.format(limit=self.daily_llm_call_limit),
                    kind=kind,
                    stage=stage,
                    snapshot=self.snapshot(),
                )
            if self.max_llm_calls and self._run_llm >= self.max_llm_calls:
                raise BudgetExhausted(
                    _R_RUN.format(kind="llm", cap=self.max_llm_calls),
                    kind=kind,
                    stage=stage,
                    snapshot=self.snapshot(),
                )
            self._run_llm += 1
            increment_counters(str(self._db_path), self._date_key, llm_delta=1)
            self._notify(stage)
            return
        if kind == "search":
            if self.max_search_calls and self._run_search >= self.max_search_calls:
                raise BudgetExhausted(
                    _R_RUN.format(kind="search", cap=self.max_search_calls),
                    kind=kind,
                    stage=stage,
                    snapshot=self.snapshot(),
                )
            self._run_search += 1
            increment_counters(str(self._db_path), self._date_key, search_delta=1)
            self._notify(stage)
            return
        raise ValueError(f"budget kind desconhecido {kind!r} — use 'llm' ou 'search'")


class _BudgetSlot:
    """Charge-on-enter context manager returned by `BudgetGuard.slot(...)`."""

    def __init__(self, guard: BudgetGuard, stage: str, kind: str) -> None:
        self._guard = guard
        self.stage = stage
        self.kind = kind

    def __enter__(self) -> BudgetGuard:
        self._guard._charge(self.kind, self.stage)
        return self._guard

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False  # errors pass through untouched (never swallowed)


# ---------- Payload codecs for the cache (LLM shape / search shape) ----------


def _llm_to_payload(response: LLMResponse) -> dict:
    return {
        "content": response.content,
        "tool_calls": response.tool_calls,
        "reasoning_details": response.reasoning_details,
        "usage": response.usage,
        "finish_reason": response.finish_reason,
    }


def _llm_from_payload(payload: dict) -> LLMResponse:
    return LLMResponse(
        content=payload.get("content", ""),
        tool_calls=payload.get("tool_calls"),
        reasoning_details=payload.get("reasoning_details"),
        usage=payload.get("usage") or {},
        finish_reason=payload.get("finish_reason", "stop"),
    )


def _llm_is_empty(response: LLMResponse) -> bool:
    return not response.content and not response.tool_calls


def search_key_payload(query: str, max_results: int, depth: str = "basic") -> list[list]:
    """Canonical search request payload for the D-09 cache key.

    Public for the search layer (services/search.py): the SearchService
    recomputes the EXACT chain key with this same builder to drive its
    after-outcome confirm (D-09 purity — PENDING rows only serve after the
    validating layer promotes them). Carries the (query, max_results,
    depth) triple deterministically; depth is the SearchService
    CONSTRUCTION parameter (LLM-08 — no Settings field, the §13-frozen
    contract stays closed) and participates in the request hash, so a
    differently-configured search misses the cache.
    """
    return [[query, max_results, depth]]


# ---------- the wrap() chain builder (D-08 composition order) ----------


def wrap(
    provider: object,
    cache: CacheService,
    limiter: RateLimiter | None,
    guard: BudgetGuard,
    *,
    stage: str,
    model: str = "",
    rpm: int = 20,
    clock=time.monotonic,
    sleep=time.sleep,
    search_depth: str = "basic",
    store_reasoning: bool = True,
) -> "GuardedLLM | GuardedSearch":
    """Build the ordered chain: cache → limiter → guard.slot → backoff → inner.

    The chain kind is derived from the provider protocol shape (chat-only →
    `GuardedLLM`/llm counter+table; search_web → `GuardedSearch`/search) —
    the ABCs are single-purpose, so the shape is authoritative. `stage` is
    the runtime stage tag (D-15 vocabulary — context, not route); `model`
    is the request's model identity for the cache key (D-09 - "" for doubles);
    `search_depth` participates ONLY in the search cache key (LLM-08
    construction parameter — no Settings field, P11-frozen config).
    clock/sleep are injectable so tests never sleep for real (P4).
    """
    if not hasattr(provider, "search_web"):
        return GuardedLLM(
            provider, cache, limiter, guard, stage=stage, model=model,
            rpm=rpm, clock=clock, sleep=sleep, store_reasoning=store_reasoning,
        )
    return GuardedSearch(
        provider, cache, limiter, guard, stage=stage, model=model,
        rpm=rpm, clock=clock, sleep=sleep, search_depth=search_depth,
    )


class _GuardedBase:
    """Shared chain logic for GuardedLLM/GuardedSearch."""

    def __init__(
        self,
        inner: object,
        cache: CacheService,
        limiter: RateLimiter | None,
        guard: BudgetGuard,
        *,
        stage: str,
        model: str,
        rpm: int,
        clock,
        sleep,
        search_depth: str = "basic",
        store_reasoning: bool = True,
    ) -> None:
        self._inner = inner
        self._cache = cache
        self._limiter = limiter
        self._guard = guard
        self._stage = stage
        self._model = model
        self._rpm = rpm
        self._clock = clock
        self._sleep = sleep
        # Search-cache key component only (LLM-08): the inner provider call
        # is unchanged — the fake ignores depth at content level, the live
        # provider reads it at its own construction site (Phase 5).
        self._search_depth = search_depth
        # Reasoning persistence (STORE_REASONING): when off, cached payloads
        # drop reasoning_details — the caller still gets the full response.
        self._store_reasoning = store_reasoning

    def _backoff(self) -> ProviderBackoff:
        return ProviderBackoff(
            self._inner, rpm=self._rpm, clock=self._clock, sleep=self._sleep
        )

    def _acquire(self) -> None:
        if self._limiter is not None:
            self._limiter.acquire()

    def slot(self):
        return self._guard.slot(self._stage, kind=self.kind)


class GuardedLLM(_GuardedBase, LLMProvider):
    """Chained LLMProvider: cache lookup first, then rate, then budget."""

    kind = "llm"

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        reasoning: bool = False,
        parallel_tool_calls: bool | None = None,
    ) -> LLMResponse:
        key = normalize_request_key(
            model=self._model,
            stage=self._stage,
            messages=messages,
            tool_choice=tool_choice,
            reasoning=reasoning,
        )
        hit = self._cache.lookup(key, kind="llm")
        if hit is not None:  # cache hit: ZERO budget charge (D-09)
            return _llm_from_payload(hit)
        scope = current_stream()
        if scope is not None and scope.cancelled():
            raise RunCancelled()
        self._acquire()
        with self.slot():
            response = self._backoff().chat(
                messages, tools, tool_choice, reasoning, parallel_tool_calls
            )
        if not self._store_reasoning:
            # Nothing downstream (agent confirm, trace, cache) may persist
            # reasoning when STORE_REASONING is off — strip at the boundary.
            response = _replace(response, reasoning_details=None)
        if _llm_is_empty(response):
            return response  # empty payload: counted, never cached (SC4)
        self._cache.pending_put(
            key, self._stage, _llm_to_payload(response), kind="llm"
        )
        return response


class GuardedSearch(_GuardedBase, SearchProvider):
    """Chained SearchProvider: same order, search counter and table."""

    kind = "search"

    def search_web(self, query: str, max_results: int = 5) -> list[dict]:
        key = normalize_request_key(
            model=self._model,
            stage=self._stage,
            messages=search_key_payload(query, max_results, self._search_depth),
            tool_choice=None,
            reasoning=False,
        )
        hit = self._cache.lookup(key, kind="search")
        if hit is not None:  # cache hit: ZERO budget charge (D-09)
            return list(hit)
        self._acquire()
        with self.slot():
            results = self._backoff().search_web(query, max_results)
        if not results:
            return results  # empty payload: counted, never cached (SC4)
        self._cache.pending_put(key, self._stage, results, kind="search")
        return results
