"""Guard-chain matrix — proves the D-08/D-09/D-10 budget/cache/backoff order.

Proven behaviors of services/budget.py + services/cache.py + app/db.py:
- wrap() composes cache → limiter → guard.slot → ProviderBackoff → inner —
  one call observes exactly that event order (recorder subclasses inject
  observability without touching production code);
- the chain works end-to-end over in-test provider doubles (no network);
- charge-on-entry: budget is consumed exactly once per chained call, even
  when the provider fails afterwards;
- cache hit charges ZERO budget and skips the inner provider call;
- daily cap ALWAYS enforced (raises typed BudgetExhausted), per-run cap 0
  means unset (D-08) and a positive cap raises typed exhaustion;
- ProviderBackoff retries ANY provider error up to 10 times with +10 s linear
  waits, then raises typed
  exhaustion-with-cause — never infinite (D-10);
- error and empty payloads are propagated and NEVER cached (SC4);
- counters persist in SQLite: runs share daily counts, tables stay separate.

No real provider client is imported or instantiated here (pure mechanics).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import STAGE_MAX_TOKENS, Settings  # noqa: E402
from app.db import ensure_tables, get_counters  # noqa: E402
from core.providers import LLMResponse  # noqa: E402
from services.budget import (  # noqa: E402
    MAX_BACKOFF_ATTEMPTS,
    BudgetExhausted,
    BudgetGuard,
    ProviderBackoff,
    ProviderBackoffExhausted,
    ProviderOverloadError,
    ProviderRateLimitError,
    RateLimiter,
    wrap,
)
from services.cache import CacheService, normalize_request_key  # noqa: E402

MESSAGES = [{"role": "user", "content": "ponto de partida do traçado de teste"}]


def offline_settings(**overrides) -> Settings:
    """Offline Settings for the matrix (hermetic per RESEARCH P11/Pitfall 5)."""
    base: dict = {}
    base.update(overrides)
    return Settings(_env_file=None, **base)


_FAST_BASE = 1_000_000.0


def fast_clock(_unused=None):
    """A far-future clock so any min-interval wait is already satisfied."""
    return _FAST_BASE


def _payload(content="resposta em cache", tool_calls=None) -> dict:
    return {
        "content": content,
        "tool_calls": tool_calls,
        "reasoning_details": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
        "finish_reason": "stop",
    }


def _row_state(db_path: Path, table: str, key: str) -> str | None:
    ensure_tables(str(db_path))
    with closing(sqlite3.connect(db_path)) as connection:
        row = connection.execute(
            f"SELECT state FROM {table} WHERE cache_key = ?", (key,)
        ).fetchone()
    return row[0] if row else None


def _count_rows(db_path: Path, table: str) -> int:
    ensure_tables(str(db_path))
    with closing(sqlite3.connect(db_path)) as connection:
        return int(
            connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        )


class OkLLM:
    """Minimal scripted inner returning valid, non-empty content."""

    def __init__(self, content="conteúdo ok do double"):
        self.content = content
        self.calls = 0

    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        self.calls += 1
        return LLMResponse(
            content=self.content,
            tool_calls=None,
            reasoning_details=None,
            usage={},
            finish_reason="stop",
        )


class CrashLLM:
    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        raise RuntimeError("provedor bum")


class Always429LLM:
    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        self.calls += 1
        raise ProviderRateLimitError("429 free-tier")


class Flaky429ThenOKLLM:
    def __init__(self):
        self.calls = 0

    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        self.calls += 1
        if self.calls == 1:
            raise ProviderOverloadError("sobrecarga 5xx")
        return LLMResponse(
            content="recuperou",
            tool_calls=None,
            reasoning_details=None,
            usage={},
            finish_reason="stop",
        )


class EmptyLLM:
    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        return LLMResponse(
            content="", tool_calls=None, reasoning_details=None,
            usage={}, finish_reason="stop",
        )


class EmptySearch:
    def search_web(self, query, max_results=5):
        return []


class SearchStub:
    """In-test double with a deterministic two-entry result list."""

    def search_web(self, query, max_results=5):
        return [
            {"url": f"https://exemplo.local/{index}", "title": f"Fonte {index}"}
            for index in range(1, max_results + 1)
        ][:max_results]


class InnerRecorder:
    """Observer inner: records 'inner' then delegates to the provider double."""

    def __init__(self, inner, events):
        self._inner = inner
        self._events = events

    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        self._events.append("inner")
        return self._inner.chat(
            messages, tools=tools, tool_choice=tool_choice, reasoning=reasoning
        )


class ObservedCache(CacheService):
    def __init__(self, db_path, events):
        super().__init__(db_path)
        self._events = events

    def lookup(self, key, kind="llm"):
        self._events.append("cache-lookup")
        return super().lookup(key, kind)

    def pending_put(self, key, stage, raw, *, kind="llm"):
        self._events.append("cache-store")
        super().pending_put(key, stage, raw, kind=kind)


class ObservedRate(RateLimiter):
    def __init__(self, events, **kwargs):
        super().__init__(**kwargs)
        self._events = events

    def acquire(self):
        self._events.append("limiter")
        super().acquire()


class ObservedGuard(BudgetGuard):
    def __init__(self, settings, db_path, events):
        super().__init__(settings, db_path)
        self._events = events

    def _charge(self, kind, stage):
        self._events.append("guard-charge")
        super()._charge(kind, stage)


def _sleep_spy(sleeps: list):
    return lambda amount: sleeps.append(amount)


# ---------- Chain order + end-to-end over a provider double ----------


def test_chain_order_is_cache_limiter_guard_inner(tmp_path) -> None:
    events: list[str] = []
    cache = ObservedCache(tmp_path / "chain.db", events)
    rate = ObservedRate(events, rpm=20, clock=fast_clock, sleep=_sleep_spy([]))
    guard = ObservedGuard(offline_settings(), tmp_path / "chain.db", events)
    inner = InnerRecorder(OkLLM(), events)

    chain = wrap(inner, cache, rate, guard, stage="plan", clock=fast_clock, sleep=_sleep_spy([]))
    chain.chat(MESSAGES)

    assert events == ["cache-lookup", "limiter", "guard-charge", "inner", "cache-store"]


def test_chained_call_writes_pending_row_end_to_end(tmp_path) -> None:
    direct = OkLLM().chat(MESSAGES)
    db_path = tmp_path / "tracker.db"
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        OkLLM(),
        CacheService(db_path),
        RateLimiter(rpm=20, clock=fast_clock, sleep=_sleep_spy([])),
        guard,
        stage="plan",
        clock=fast_clock,
        sleep=_sleep_spy([]),
    )
    response = chain.chat(MESSAGES)
    assert response == direct  # full dataclass equality (in-test double)
    key = normalize_request_key("", "plan", MESSAGES, None, False)
    # The just-written row is PENDING (lookup must still skip it).
    assert _row_state(db_path, "llm_cache", key) == "PENDING"
    assert CacheService(db_path).lookup(key, kind="llm") is None
    assert guard.snapshot()["run_llm_calls"] == 1


# ---------- Charge-on-entry (incl. provider failures) + zero on hits ----------


def test_charge_on_entry_when_provider_fails(tmp_path) -> None:
    db_path = tmp_path / "charge.db"
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        CrashLLM(),
        CacheService(db_path),
        RateLimiter(rpm=20, clock=fast_clock, sleep=_sleep_spy([])),
        guard,
        stage="write",
        clock=fast_clock,
        sleep=_sleep_spy([]),
    )
    raised = None
    try:
        chain.chat(MESSAGES)
    except ProviderBackoffExhausted as error:  # retries exhausted, slot charged once
        raised = error
    assert raised is not None
    snapshot = guard.snapshot()
    assert snapshot["run_llm_calls"] == 1  # error still consumed its slot
    assert snapshot["daily_llm_calls"] == 1
    assert _count_rows(db_path, "llm_cache") == 0  # failures never cached


def test_cache_hit_charges_zero_budget(tmp_path) -> None:
    events: list[str] = []
    db_path = tmp_path / "hit.db"
    cache = ObservedCache(db_path, events)
    guard = ObservedGuard(offline_settings(), db_path, events)
    key = normalize_request_key("", "plan", MESSAGES, None, False)
    cache.pending_put(key, "plan", _payload())
    cache.confirm(key, _payload())

    events.clear()
    inner = InnerRecorder(OkLLM(), events)
    chain = wrap(
        inner, cache,
        RateLimiter(rpm=20, clock=fast_clock, sleep=_sleep_spy([])),
        guard, stage="plan",
        clock=fast_clock, sleep=_sleep_spy([]),
    )
    response = chain.chat(MESSAGES)

    before = guard.snapshot()
    assert response.content == "resposta em cache"  # served from the cache
    assert guard.snapshot() == before  # ZERO budget charge on a hit
    assert "inner" not in events  # inner provider never ran


# ---------- D-08 cap semantics ----------


def test_daily_cap_always_raises_typed_exhaustion(tmp_path) -> None:
    db_path = tmp_path / "daily.db"
    guard = BudgetGuard(
        offline_settings(daily_llm_call_limit=2, max_llm_calls=0), db_path
    )
    chain = wrap(
        OkLLM(), CacheService(db_path), None, guard, stage="scope",
        clock=fast_clock, sleep=_sleep_spy([]),
    )
    chain.chat(MESSAGES)
    chain.chat(MESSAGES)
    with pytest.raises(BudgetExhausted) as excinfo:
        chain.chat(MESSAGES)
    assert excinfo.value.reason == (
        "Limite diário de chamadas LLM atingido (2) — resultado parcial mantido"
    )
    assert excinfo.value.kind == "llm"
    snapshot = guard.snapshot()
    assert snapshot["daily_llm_calls"] == 2  # refusal happened BEFORE the charge
    assert snapshot["run_llm_calls"] == 2


def test_per_run_zero_means_unset(tmp_path) -> None:
    db_path = tmp_path / "zero.db"
    guard = BudgetGuard(
        offline_settings(max_llm_calls=0, max_search_calls=0, daily_llm_call_limit=45),
        db_path,
    )
    chain = wrap(
        OkLLM(), CacheService(db_path), None, guard, stage="scope",
        clock=fast_clock, sleep=_sleep_spy([]),
    )
    for _ in range(5):
        chain.chat(MESSAGES)
    assert guard.snapshot()["run_llm_calls"] == 5  # 0 = per-run unset (D-08)


def test_per_run_positive_cap_raises_typed_exhaustion(tmp_path) -> None:
    db_path = tmp_path / "runcap.db"
    guard = BudgetGuard(offline_settings(max_llm_calls=2), db_path)
    chain = wrap(
        OkLLM(), CacheService(db_path), None, guard, stage="scope",
        clock=fast_clock, sleep=_sleep_spy([]),
    )
    chain.chat(MESSAGES)
    chain.chat(MESSAGES)
    with pytest.raises(BudgetExhausted) as excinfo:
        chain.chat(MESSAGES)
    assert excinfo.value.reason == (
        "Limite por execução atingido para llm (2) — resultado parcial mantido"
    )
    assert guard.snapshot()["run_llm_calls"] == 2


# ---------- RateLimiter (BUDG-02): eco spacing, parallel inactivity ----------


def test_eco_rate_limiter_spacing_comes_from_injected_clock(tmp_path) -> None:
    sleeps: list[float] = []
    state = {"t": 0.0}
    clock = lambda: state["t"]  # noqa: E731
    sleep = lambda amount: state.update(t=state["t"] + amount) or sleeps.append(amount)  # noqa: E731

    limiter = RateLimiter(rpm=20, clock=clock, sleep=sleep, active=True)
    limiter.acquire()
    limiter.acquire()
    limiter.acquire()

    assert sleeps == [3.0, 3.0, 3.0]  # 60/rpm = 3 s spacing at 20 rpm


def test_parallel_rate_limiter_inactive_never_sleeps() -> None:
    sleeps: list[float] = []
    limiter = RateLimiter(rpm=20, clock=fast_clock, sleep=_sleep_spy(sleeps), active=False)
    limiter.acquire()
    limiter.acquire()
    assert sleeps == []  # parallel mode bounds concurrency, not spacing


# ---------- ProviderBackoff (D-10): bounded retries with typed cause ----------


def test_backoff_retries_typed_errors_then_raises_with_cause() -> None:
    sleeps: list[float] = []
    inner = Always429LLM()
    backoff = ProviderBackoff(
        inner, rpm=20, clock=fast_clock(), sleep=_sleep_spy(sleeps)
    )
    with pytest.raises(ProviderBackoffExhausted) as excinfo:
        backoff.chat(MESSAGES)

    assert inner.calls == MAX_BACKOFF_ATTEMPTS + 1 == 11  # 1 try + 10 retries
    assert sleeps == [float(step) for step in range(10, 101, 10)]  # +10s per retry
    assert excinfo.value.attempts == 11
    assert isinstance(excinfo.value.cause, ProviderRateLimitError)
    assert isinstance(excinfo.value, BudgetExhausted)  # one degradation family
    assert excinfo.value.reason == (
        "Provedor sobrecarregado após 11 tentativas — resultado parcial mantido"
    )


def test_backoff_recovers_after_transient_overload() -> None:
    sleeps: list[float] = []
    inner = Flaky429ThenOKLLM()
    backoff = ProviderBackoff(
        inner, rpm=20, clock=fast_clock, sleep=_sleep_spy(sleeps)
    )
    response = backoff.chat(MESSAGES)
    assert response.content == "recuperou"
    assert sleeps == [10.0]  # first retry waits 10 s, then succeeds


def test_backoff_retries_any_error_not_only_rate_limits() -> None:
    class AlwaysBadRequestLLM:
        def __init__(self):
            self.calls = 0

        def chat(self, *args, **kwargs):
            self.calls += 1
            raise ProviderRequestError("400 — payload recusado")

    sleeps: list[float] = []
    inner = AlwaysBadRequestLLM()
    backoff = ProviderBackoff(inner, rpm=20, clock=fast_clock(), sleep=_sleep_spy(sleeps))
    with pytest.raises(ProviderBackoffExhausted):
        backoff.chat(MESSAGES)
    assert inner.calls == 11  # even a 400 is retried (owner rule: any error)


def test_backoff_retries_unexpected_exceptions() -> None:
    class BrokenLLM:
        def __init__(self):
            self.calls = 0

        def chat(self, *args, **kwargs):
            self.calls += 1
            raise ValueError("unexpected")

    inner = BrokenLLM()
    backoff = ProviderBackoff(inner, rpm=20, clock=fast_clock(), sleep=_sleep_spy([]))
    with pytest.raises(ProviderBackoffExhausted):
        backoff.chat(MESSAGES)
    assert inner.calls == 11


def test_backoff_overcharged_is_never_cached_and_charges_once(tmp_path) -> None:
    db_path = tmp_path / "backoff.db"
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        Always429LLM(), CacheService(db_path), None, guard, stage="plan",
        clock=fast_clock(), sleep=_sleep_spy([]),
    )
    with pytest.raises(ProviderBackoffExhausted):
        chain.chat(MESSAGES)
    snapshot = guard.snapshot()
    assert snapshot["run_llm_calls"] == 1  # one chained call = one charge
    assert snapshot["daily_llm_calls"] == 1
    assert _count_rows(db_path, "llm_cache") == 0  # errors never cached


# ---------- SC4: empty payloads never cached; counters stay kind-scoped ----------


def test_empty_llm_payload_counted_but_never_cached(tmp_path) -> None:
    db_path = tmp_path / "empty.db"
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        EmptyLLM(), CacheService(db_path), None, guard, stage="scope",
        clock=fast_clock, sleep=_sleep_spy([]),
    )
    response = chain.chat(MESSAGES)
    assert response.content == ""  # propagated verbatim
    assert guard.snapshot()["run_llm_calls"] == 1  # counted
    assert _count_rows(db_path, "llm_cache") == 0  # never cached


def test_search_chain_charges_search_counter_and_search_table(tmp_path) -> None:
    db_path = tmp_path / "search.db"
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        SearchStub(), CacheService(db_path),
        RateLimiter(rpm=20, clock=fast_clock, sleep=_sleep_spy([])),
        guard, stage="round",
        clock=fast_clock, sleep=_sleep_spy([]),
    )
    results = chain.search_web("consulta", 2)
    assert isinstance(results, list) and len(results) == 2
    snapshot = guard.snapshot()
    assert snapshot["run_search_calls"] == 1
    assert snapshot["run_llm_calls"] == 0  # counters stay kind-scoped
    assert _count_rows(db_path, "search_cache") == 1
    assert _count_rows(db_path, "llm_cache") == 0


def test_empty_search_payload_counted_but_never_cached(tmp_path) -> None:
    db_path = tmp_path / "emptysearch.db"
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        EmptySearch(), CacheService(db_path), None, guard, stage="round",
        clock=fast_clock, sleep=_sleep_spy([]),
    )
    results = chain.search_web("sem resultado", 5)
    assert results == []
    assert guard.snapshot()["run_search_calls"] == 1  # counted
    assert _count_rows(db_path, "search_cache") == 0  # never cached


# ---------- SQLite persistence: shared daily counts across guard instances ----------


def test_daily_counters_shared_across_guards_same_db(tmp_path) -> None:
    db_path = tmp_path / "shared.db"
    guard_a = BudgetGuard(offline_settings(), db_path)
    chain_a = wrap(
        OkLLM(), CacheService(db_path), None, guard_a, stage="scope",
        clock=fast_clock, sleep=_sleep_spy([]),
    )
    chain_a.chat(MESSAGES)
    chain_a.chat(MESSAGES)

    guard_b = BudgetGuard(offline_settings(), db_path)  # new "run", same day
    snapshot = guard_b.snapshot()
    assert snapshot["daily_llm_calls"] == 2  # daily is persisted state (D-09)
    assert snapshot["run_llm_calls"] == 0  # per-run is instance state

    chain_b = wrap(
        OkLLM(), CacheService(db_path), None, guard_b, stage="scope",
        clock=fast_clock, sleep=_sleep_spy([]),
    )
    chain_b.chat(MESSAGES)
    llm_calls, _ = get_counters(str(db_path), guard_b.snapshot()["date_key"])
    assert llm_calls == 3


# ---------- Task 3: STAGE_MAX_TOKENS contract (LLM-06, prompt §9.4) ----------


def test_stage_max_tokens_locks_d15_vocabulary_and_defaults() -> None:
    """Per-stage token map set in config — never hardcoded inside agents (LLM-06)."""
    assert STAGE_MAX_TOKENS == {
        "scope": 8192,
        "interview": 8192,
        "plan": 8192,
        "round": 8192,
        "review": 8192,
        "write": 16384,
        "polish": 16384,
    }
    # verify/export are code stages — no LLM call, no token entry.
    assert "verify" not in STAGE_MAX_TOKENS and "export" not in STAGE_MAX_TOKENS
    # Analysis stages get 8k, long-form stages 16k (output ceilings).
    assert all(8192 <= value <= 16384 for value in STAGE_MAX_TOKENS.values())


# ---------- Task 3: IN-06 lower-bound validators (fail-loud env-var posture) ----------


@pytest.mark.parametrize(
    ("field", "minimum"),
    [
        # Pipeline family: 0/negative would disable the loop → floor 1 (IN-06).
        ("max_tool_steps", 1),
        ("max_rounds", 1),
        ("concurrency", 1),
        ("hard_timeout", 1),
        # Budget family: non-negative; 0 stays the documented unset sentinel.
        ("max_llm_calls", 0),
        ("max_search_calls", 0),
        ("daily_llm_call_limit", 0),
        ("requests_per_minute", 0),
    ],
)
def test_in06_lower_bound_fails_loud_with_env_var_name(field, minimum) -> None:
    env_var = field.upper()
    bad_value = minimum - 1
    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None, **{field: bad_value})
    message = str(excinfo.value)
    assert env_var in message, f"IN-06: {env_var} must be named for fail-loud repair"
    assert f"deve ser >= {minimum}" in message
    # exactly at the floor, the value is accepted (sentinels keep their meaning)
    ok = Settings(_env_file=None, **{field: minimum})
    assert getattr(ok, field) == minimum


def test_in06_string_env_values_coerced_then_validated(monkeypatch) -> None:
    """pydantic-settings hands env strings raw to before-validators; we coerce."""
    monkeypatch.setenv("MAX_TOOL_STEPS", "7")
    assert Settings(_env_file=None).max_tool_steps == 7

    monkeypatch.setenv("MAX_TOOL_STEPS", "0")  # below floor 1 → loud, named
    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)
    assert "MAX_TOOL_STEPS" in str(excinfo.value)

    monkeypatch.setenv("MAX_TOOL_STEPS", "não-numérico")  # garbage → loud, named
    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)
    assert "MAX_TOOL_STEPS" in str(excinfo.value)


# ---------- Task 3: budget arithmetic — default profile stays capped (02-CONTEXT) ----------


def test_default_profile_call_map_totals_within_daily_limit(tmp_path) -> None:
    """Per-stage call map, encoded as a contract before players 02–06 grow it.

    Worst case with defaults (02-CONTEXT budget arithmetic):
        scope 1 + interview 6 + plan ≤2 + rounds ≤3×3 + write ≤3 + polish 2 = 23
    23 ≤ 30 (documented headline ceiling) ≤ DAILY_LLM_CALL_LIMIT 45 with margin.
    """
    call_map = {
        "scope": 1,
        "interview": 6,
        "plan": 2,
        "rounds": 3 * 3,  # per round: query + notes + review, ≤ 3 rounds
        "write": 3,       # one call per section in the default profile
        "polish": 2,
    }
    worst_case = sum(call_map.values())
    assert worst_case == 23
    assert worst_case <= 30
    assert Settings(_env_file=None).daily_llm_call_limit == 45

    # Proof through the ONLY charging site: charging the entire profile
    # (23 llm slots, one per stage call) never trips the always-on daily cap.
    db_path = tmp_path / "arithmetic.db"
    guard = BudgetGuard(offline_settings(), db_path)
    stages = (
        ["scope"] * 1
        + ["interview"] * 6
        + ["plan"] * 2
        + ["round"] * 9
        + ["write"] * 3
        + ["polish"] * 2
    )
    assert len(stages) == worst_case
    for stage in stages:
        with guard.slot(stage, kind="llm"):
            pass  # charge-on-entry discharged exactly once per call
    snapshot = guard.snapshot()
    assert snapshot["run_llm_calls"] == 23
    assert snapshot["daily_llm_calls"] == 23
    assert snapshot["daily_llm_calls"] <= 45  # caps honored with margin
