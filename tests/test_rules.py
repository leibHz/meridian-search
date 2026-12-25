"""Live-config contract — locks the fail-closed check of core/rules.py.

The app has ONE mode (live). The refusal strings below are LOCKED verbatim:
tests assert exact equality, never substring — only the RECEIVED llm_model
value is interpolated into the model-shape reason. The reason names the
FIRST failed check in sequence LLM_MODEL (empty before malformed shape) ->
LLM_API_KEY -> TAVILY_API_KEY.

Hermeticity: Settings are built explicitly with _env_file=None — the repo
.env is never loaded (RESEARCH Pitfall 5); no openai/tavily names appear in
this matrix.
"""

from __future__ import annotations

import pytest

from app.config import Settings
from core.rules import LiveDecision, LiveDenied, evaluate_live, require_live

# Locked strings
R_MODEL_EMPTY = (
    "LLM_MODEL não definido — configure no .env antes de executar no modo live."
)
R_MODEL_SHAPE = "LLM_MODEL deve ter o formato vendor/model — recebido: '{value}'"
R_LLM_API_KEY = (
    "LLM_API_KEY não definida — configure no .env antes de executar no modo live."
)
R_TAVILY_API_KEY = (
    "TAVILY_API_KEY não definida — configure no .env antes de executar no modo live."
)


def live_settings(**overrides) -> Settings:
    """Live-ready base Settings; every scenario flips exactly what it names."""
    base: dict = {
        "llm_model": "vendor/model",
        "llm_api_key": "k-llm",
        "tavily_api_key": "k-tavily",
        "search_provider": "tavily",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_complete_configuration_is_allowed() -> None:
    decision = evaluate_live(live_settings())
    assert decision == LiveDecision(True, "ok")
    assert require_live(live_settings()) == decision


def test_empty_model_refusal_is_the_exact_locked_string() -> None:
    decision = evaluate_live(live_settings(llm_model=""))
    assert decision.allowed is False
    assert decision.reason == R_MODEL_EMPTY


@pytest.mark.parametrize(
    "model",
    ["minimaxflash", "a/", "/b", "a/b/c", "a b/c", "vendor/mod el"],
)
def test_malformed_model_shape_is_refused(model: str) -> None:
    decision = evaluate_live(live_settings(llm_model=model))
    assert decision.allowed is False
    assert decision.reason == R_MODEL_SHAPE.format(value=model)


@pytest.mark.parametrize(
    "model", ["vendor/model", "vendor-of-owner/model:free", "openrouter/some.model-1"]
)
def test_any_vendor_model_shape_is_accepted(model: str) -> None:
    assert evaluate_live(live_settings(llm_model=model)).allowed is True


def test_missing_llm_api_key_refusal_is_locked() -> None:
    decision = evaluate_live(live_settings(llm_api_key=""))
    assert (decision.allowed, decision.reason) == (False, R_LLM_API_KEY)


def test_missing_tavily_api_key_refusal_is_locked() -> None:
    decision = evaluate_live(live_settings(tavily_api_key=""))
    assert (decision.allowed, decision.reason) == (False, R_TAVILY_API_KEY)


def test_first_failed_condition_wins() -> None:
    """Order lock: model (empty, then shape) -> LLM key -> Tavily key."""
    nothing = Settings(_env_file=None)
    assert evaluate_live(nothing).reason == R_MODEL_EMPTY
    assert evaluate_live(
        live_settings(llm_model="bad", llm_api_key="", tavily_api_key="")
    ).reason == R_MODEL_SHAPE.format(value="bad")
    assert evaluate_live(
        live_settings(llm_api_key="", tavily_api_key="")
    ).reason == R_LLM_API_KEY


def test_echoed_model_value_is_stripped_of_control_characters() -> None:
    """IN-05: an ANSI-bearing model string never reaches a log/UI sink raw."""
    decision = evaluate_live(live_settings(llm_model="\x1b[31mbad\x07"))
    assert decision.allowed is False
    assert "\x1b" not in decision.reason and "\x07" not in decision.reason
    assert decision.reason == R_MODEL_SHAPE.format(value="[31mbad")


def test_require_live_raises_with_the_decision_attached() -> None:
    with pytest.raises(LiveDenied) as excinfo:
        require_live(live_settings(tavily_api_key=""))
    assert excinfo.value.decision.reason == R_TAVILY_API_KEY
    assert str(excinfo.value) == R_TAVILY_API_KEY


def test_decision_is_immutable() -> None:
    decision = evaluate_live(live_settings())
    with pytest.raises(AttributeError):
        decision.allowed = False  # type: ignore[misc]


# ---------- provider-aware readiness (meridian.json) ----------


def test_duckduckgo_needs_no_search_key() -> None:
    s = Settings(_env_file=None, llm_model="a/b", llm_api_key="k", search_provider="duckduckgo")
    assert evaluate_live(s).allowed


def test_tavily_still_requires_key() -> None:
    s = Settings(
        _env_file=None, llm_model="a/b", llm_api_key="k",
        search_provider="tavily", tavily_api_key="",
    )
    assert "TAVILY_API_KEY" in evaluate_live(s).reason


def test_stage_override_names_its_own_env_var() -> None:
    s = Settings(
        _env_file=None,
        llm_model="a/b",
        llm_api_key="k",
        search_provider="duckduckgo",
        stage_endpoints={"write": {"base_url": "http://x", "api_key_env": "LOCAL_KEY"}},
    )
    decision = evaluate_live(s)
    assert not decision.allowed
    assert "LOCAL_KEY" in decision.reason


def test_searxng_requires_base_url() -> None:
    s = Settings(_env_file=None, llm_model="a/b", llm_api_key="k", search_provider="searxng")
    assert "SEARXNG" in evaluate_live(s).reason.upper()


def test_unknown_search_provider_is_refused() -> None:
    s = Settings(_env_file=None, llm_model="a/b", llm_api_key="k", search_provider="brave")
    assert "desconhecido" in evaluate_live(s).reason


def test_missing_group_endpoint_is_refused_with_group_name() -> None:
    s = Settings(
        _env_file=None,
        llm_model="a/b",
        llm_api_key="k",
        search_provider="duckduckgo",
        stage_endpoints={"write": {"base_url": "http://x", "api_key": "k"}},
    )
    decision = evaluate_live(s)
    assert not decision.allowed
    assert "research" in decision.reason


def test_research_model_alone_is_enough() -> None:
    s = Settings(_env_file=None, research_model="a/b", llm_api_key="k", search_provider="duckduckgo")
    assert evaluate_live(s).allowed
