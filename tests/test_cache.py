"""Cache purity lifecycle — PENDING invisible, CONFIRMED served, drop removes.

Encodes AI-SPEC "put after validation/repair" as an executable boundary so
plan-04's BaseAgent implements the call sites verbatim:

- The guard chain (services/budget.wrap()) performs `pending_put`
  immediately after a SUCCESSFUL provider call (chain purity: error and
  empty payloads never reach the cache at all — ROADMAP SC4).
- `confirm()` / `drop()` belong to the AGENT layer (BaseAgent, plan 04),
  which alone knows the validation/repair outcome:

      pending_put(key, stage, raw)  →  chain, after successful call
      confirm(key, payload)         →  agent, after Pydantic validation passes
      drop(key)                     →  agent, after validation/repair failure

- `lookup()` serves ONLY CONFIRMED rows; PENDING rows are skipped, so an
  unvalidated (or repair-failed) payload can never be served (T-02-01).

All tests are hermetic: tmp_path SQLite, offline Settings with the env file
explicitly disabled, no real provider client anywhere.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

from app.config import Settings  # noqa: E402
from app.db import ensure_tables  # noqa: E402
from core.providers import LLMResponse  # noqa: E402
from services.budget import (  # noqa: E402
    BudgetGuard,
    ProviderBackoffExhausted,
    ProviderRateLimitError,
    wrap,
)
from services.cache import CacheService, normalize_request_key  # noqa: E402

MESSAGES = [{"role": "user", "content": "consulta de pureza do cache"}]


def offline_settings(**overrides) -> Settings:
    """Offline Settings, hermetic: the repo .env is never read (WR-01 pattern)."""
    base: dict = {}
    base.update(overrides)
    return Settings(_env_file=None, **base)


def fast_clock(_unused=None):
    """A far-future clock so any min-interval wait is already satisfied (P4)."""
    return 1_000_000.0


def _silence_sleep(_amount):
    return None  # P4: tests never sleep for real


def _row_count(db_path: Path, table: str) -> int:
    ensure_tables(str(db_path))
    with closing(sqlite3.connect(db_path)) as connection:
        return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


class OkLLM:
    """Provider that succeeds with valid, non-empty content."""

    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        return LLMResponse(
            content="payload pronto para validação",
            tool_calls=None,
            reasoning_details=None,
            usage={},
            finish_reason="stop",
        )


class CrashLLM:
    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        raise RuntimeError("provedor bum")


class Always429LLM:
    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        raise ProviderRateLimitError("429 free-tier")


class EmptyLLM:
    def chat(self, messages, tools=None, tool_choice=None, reasoning=False, parallel_tool_calls=None):
        return LLMResponse(
            content="", tool_calls=None, reasoning_details=None,
            usage={}, finish_reason="stop",
        )


# ---------- PENDING/CONFIRMED lifecycle (the agent-layer boundary) ----------


def test_pending_row_is_invisible_until_confirmed(tmp_path) -> None:
    db_path = tmp_path / "cache.db"
    cache = CacheService(db_path)
    key = normalize_request_key("", "plan", MESSAGES, None, False)

    cache.pending_put(key, "plan", {"content": "raw da cadeia"}, kind="llm")
    assert cache.lookup(key, kind="llm") is None  # PENDING is never served

    cache.confirm(key, {"content": "validado pelo agente"}, kind="llm")
    assert cache.lookup(key, kind="llm") == {"content": "validado pelo agente"}


def test_confirm_payload_replaces_the_pending_raw(tmp_path) -> None:
    """The confirmed payload is the validated one, not the chain's raw."""
    db_path = tmp_path / "cache.db"
    cache = CacheService(db_path)
    key = normalize_request_key("", "write", MESSAGES, None, False)

    cache.pending_put(key, "write", {"content": "bruto"}, kind="llm")
    cache.confirm(key, {"content": "pós-validação"}, kind="llm")
    assert cache.lookup(key, kind="llm") == {"content": "pós-validação"}


def test_drop_removes_the_row_repair_failure_path(tmp_path) -> None:
    db_path = tmp_path / "cache.db"
    cache = CacheService(db_path)
    key = normalize_request_key("", "write", MESSAGES, None, False)

    cache.pending_put(key, "write", {"content": "irrecuperável"}, kind="llm")
    cache.drop(key, kind="llm")  # agent-layer repair/repair-failure path
    assert cache.lookup(key, kind="llm") is None
    assert _row_count(db_path, "llm_cache") == 0


def test_kinds_stay_table_scoped(tmp_path) -> None:
    db_path = tmp_path / "cache.db"
    cache = CacheService(db_path)
    key = normalize_request_key("", "round", [["query", 2]], None, False)

    cache.pending_put(key, "round", [{"url": "fuente://a"}], kind="search")
    cache.confirm(key, [{"url": "fuente://a"}], kind="search")
    assert cache.lookup(key, kind="search") == [{"url": "fuente://a"}]
    assert cache.lookup(key, kind="llm") is None  # no cross-table leak


def test_unknown_kind_fails_loud(tmp_path) -> None:
    cache = CacheService(tmp_path / "cache.db")
    with pytest.raises(ValueError, match="kind"):
        cache.lookup("qualquer-chave", kind="pessoa")


# ---------- Chain purity: put after success; error/empty never cached ----------


def test_chain_puts_pending_after_successful_call(tmp_path) -> None:
    """Chain does pending_put on success; only agent confirm() makes it visible."""
    db_path = tmp_path / "chain.db"
    cache = CacheService(db_path)
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        OkLLM(), cache, None, guard, stage="plan",
        clock=fast_clock, sleep=_silence_sleep,
    )
    response = chain.chat(MESSAGES)

    assert response.content == "payload pronto para validação"
    key = normalize_request_key("", "plan", MESSAGES, None, False)
    assert cache.lookup(key, kind="llm") is None  # PENDING — agent confirms
    with closing(sqlite3.connect(db_path)) as connection:
        state = connection.execute(
            "SELECT state FROM llm_cache WHERE cache_key = ?", (key,)
        ).fetchone()
    assert state is not None and state[0] == "PENDING"
    cache.confirm(key, {"content": "validado"}, kind="llm")
    assert cache.lookup(key, kind="llm") == {"content": "validado"}  # lifecycle closes


def test_chain_never_caches_on_provider_error(tmp_path) -> None:
    db_path = tmp_path / "error.db"
    cache = CacheService(db_path)
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        CrashLLM(), cache, None, guard, stage="plan",
        clock=fast_clock, sleep=_silence_sleep,
    )
    from services.budget import ProviderBackoffExhausted

    with pytest.raises(ProviderBackoffExhausted):
        chain.chat(MESSAGES)
    key = normalize_request_key("", "plan", MESSAGES, None, False)
    assert cache.lookup(key, kind="llm") is None
    assert _row_count(db_path, "llm_cache") == 0


def test_chain_backoff_exhaustion_never_caches(tmp_path) -> None:
    """The typed degradation path (3 bounded attempts) also leaves no row."""
    db_path = tmp_path / "backoff.db"
    cache = CacheService(db_path)
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        Always429LLM(), cache, None, guard, stage="scope",
        clock=fast_clock, sleep=_silence_sleep,
    )
    with pytest.raises(ProviderBackoffExhausted):
        chain.chat(MESSAGES)
    key = normalize_request_key("", "scope", MESSAGES, None, False)
    assert cache.lookup(key, kind="llm") is None
    assert _row_count(db_path, "llm_cache") == 0


def test_chain_never_caches_empty_payload(tmp_path) -> None:
    db_path = tmp_path / "empty.db"
    cache = CacheService(db_path)
    guard = BudgetGuard(offline_settings(), db_path)
    chain = wrap(
        EmptyLLM(), cache, None, guard, stage="write",
        clock=fast_clock, sleep=_silence_sleep,
    )
    response = chain.chat(MESSAGES)
    assert response.content == ""  # propagated verbatim
    assert _row_count(db_path, "llm_cache") == 0  # empty payload: counted, never cached
