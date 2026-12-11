"""`load_settings` bridge + per-stage model/endpoint resolution (spec §3/§4)."""

from __future__ import annotations

import json

from app.config import REASONING_STAGES, Settings, load_settings


def test_model_resolution_order():
    s = Settings(
        _env_file=None,
        llm_model="v/base",
        research_model="v/strong",
        writing_model="v/cheap",
        stage_models={"polish": "v/other"},
    )
    assert s.model_for("plan") == "v/strong"
    assert s.model_for("write") == "v/cheap"
    assert s.model_for("polish") == "v/other"
    assert s.model_for("round") == "v/strong"


def test_single_model_fallback():
    s = Settings(_env_file=None, llm_model="v/base")
    assert s.model_for("write") == "v/base"
    assert s.model_for("scope") == "v/base"


def test_endpoint_override_wins_over_shared():
    s = Settings(
        _env_file=None,
        llm_base_url="https://shared",
        llm_api_key="shared-key",
        stage_endpoints={
            "research": {"base_url": "https://research", "api_key": "research-key"},
            "write": {"base_url": "http://local", "api_key": "local-key"},
        },
    )
    assert s.endpoint_for("write") == ("http://local", "local-key")
    assert s.endpoint_for("plan") == ("https://research", "research-key")


def test_no_endpoint_fallback_when_groups_are_configured():
    s = Settings(
        _env_file=None,
        llm_base_url="https://shared",
        llm_api_key="shared-key",
        stage_endpoints={"write": {"base_url": "http://local", "api_key": "local-key"}},
    )
    # research group is NOT configured: no silent fallback to the shared key
    assert s.endpoint_for("plan") == ("", "")
    assert s.endpoint_for("write") == ("http://local", "local-key")


def test_legacy_shared_endpoint_applies_when_nothing_is_configured():
    s = Settings(_env_file=None, llm_base_url="https://shared", llm_api_key="shared-key")
    assert s.endpoint_for("plan") == ("https://shared", "shared-key")
    assert s.endpoint_for("write") == ("https://shared", "shared-key")


def test_reasoning_stages_is_fixed_not_a_setting():
    assert REASONING_STAGES == frozenset({"plan", "criteria", "writing"})
    assert "reasoning_stages" not in Settings.model_fields


def test_load_settings_without_json_keeps_legacy_env(tmp_path):
    settings = load_settings(tmp_path)
    assert settings.search_provider == "duckduckgo"
    assert settings.llm_model == ""


def test_load_settings_reads_json_and_resolves_secret(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    (tmp_path / ".env").write_text("LLM_API_KEY=from-dotenv\n", encoding="utf-8")
    (tmp_path / "meridian.json").write_text(
        json.dumps({
            "llm": {
                "base_url": "https://openrouter.ai/api/v1",
                "api_key_env": "LLM_API_KEY",
                "models": {"research": "v/strong", "writing": "v/cheap"},
            },
            "search": {"provider": "tavily", "tavily": {"api_key_env": "TAVILY_API_KEY", "depth": "advanced"}},
            "pipeline": {"max_rounds": 2},
            "budget": {"daily_llm_call_limit": 10},
        }),
        encoding="utf-8",
    )
    settings = load_settings(tmp_path)
    assert settings.llm_api_key == "from-dotenv"
    assert settings.model_for("plan") == "v/strong"
    assert settings.model_for("write") == "v/cheap"
    assert settings.search_provider == "tavily"
    assert settings.search_depth == "advanced"
    assert settings.max_rounds == 2
    assert settings.daily_llm_call_limit == 10


def test_load_settings_machine_env_beats_dotenv(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "from-machine")
    (tmp_path / ".env").write_text("LLM_API_KEY=from-dotenv\n", encoding="utf-8")
    (tmp_path / "meridian.json").write_text(
        json.dumps({"llm": {"api_key_env": "LLM_API_KEY"}}), encoding="utf-8"
    )
    assert load_settings(tmp_path).llm_api_key == "from-machine"


def test_unresolved_named_secret_does_not_fall_back_to_legacy(tmp_path, monkeypatch):
    from core.rules import evaluate_live

    monkeypatch.delenv("MISSING_CUSTOM", raising=False)
    (tmp_path / ".env").write_text("LLM_API_KEY=legacy-key\n", encoding="utf-8")
    (tmp_path / "meridian.json").write_text(
        json.dumps({
            "llm": {
                "api_key_env": "MISSING_CUSTOM",
                "models": {"research": "a/b", "writing": "a/b"},
            }
        }),
        encoding="utf-8",
    )
    settings = load_settings(tmp_path)
    assert settings.llm_api_key == ""  # never the legacy key
    assert "MISSING_CUSTOM" in evaluate_live(settings).reason


def test_tavily_custom_env_name_appears_in_refusal():
    from core.rules import evaluate_live

    settings = Settings(
        _env_file=None,
        llm_model="a/b",
        llm_api_key="k",
        search_provider="tavily",
        tavily_api_key="",
        tavily_api_key_env="MY_TAVILY",
    )
    assert "MY_TAVILY" in evaluate_live(settings).reason


def test_json_present_ignores_legacy_non_secrets(tmp_path):
    (tmp_path / ".env").write_text(
        "MAX_ROUNDS=9\nLLM_MODEL=legacy/model\nLLM_API_KEY=legacy-key\n", encoding="utf-8"
    )
    (tmp_path / "meridian.json").write_text(
        json.dumps({"search": {"provider": "duckduckgo"}}), encoding="utf-8"
    )
    settings = load_settings(tmp_path)
    assert settings.max_rounds == 3  # code default, not the legacy 9
    assert settings.llm_model == ""  # undefined, not legacy/model
    assert settings.llm_api_key == "legacy-key"  # secrets still come from .env


def test_without_json_legacy_env_still_applies(tmp_path):
    (tmp_path / ".env").write_text("MAX_ROUNDS=9\nLLM_MODEL=legacy/model\n", encoding="utf-8")
    settings = load_settings(tmp_path)
    assert settings.max_rounds == 9
    assert settings.llm_model == "legacy/model"


def test_include_images_is_loaded_from_output(tmp_path):
    (tmp_path / "meridian.json").write_text(
        json.dumps({"output": {"include_images": False}}), encoding="utf-8"
    )
    assert load_settings(tmp_path).include_images is False


def test_load_settings_stage_endpoint_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_KEY", "local-secret")
    (tmp_path / "meridian.json").write_text(
        json.dumps({
            "llm": {
                "api_key_env": "LLM_API_KEY",
                "endpoints": {"write": {"base_url": "http://local", "api_key_env": "LOCAL_KEY"}},
            }
        }),
        encoding="utf-8",
    )
    settings = load_settings(tmp_path)
    assert settings.endpoint_for("write") == ("http://local", "local-secret")
