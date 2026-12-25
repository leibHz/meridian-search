"""`meridian.json` persistence contracts: atomic save, snapshot merge, repair."""

from __future__ import annotations

import pytest

from core.meridian import ConfigError
from services.configfile import (
    config_path,
    load_raw,
    merged_for_save,
    save_raw,
    snapshot_from_settings,
)


def test_save_and_load_round_trip(tmp_path):
    save_raw(tmp_path, {"search": {"provider": "tavily"}})
    data, error = load_raw(tmp_path)
    assert error is None
    assert data["search"]["provider"] == "tavily"


def test_save_is_atomic_and_leaves_no_tmp(tmp_path):
    save_raw(tmp_path, {"pipeline": {"max_rounds": 2}})
    assert config_path(tmp_path).is_file()
    assert not (tmp_path / "meridian.json.tmp").exists()


def test_invalid_save_preserves_previous_file(tmp_path):
    save_raw(tmp_path, {"search": {"provider": "tavily"}})
    before = config_path(tmp_path).read_bytes()
    with pytest.raises(ConfigError):
        save_raw(tmp_path, {"search": {"provider": "bing"}})
    assert config_path(tmp_path).read_bytes() == before


def test_load_raw_never_raises_on_broken_file(tmp_path):
    config_path(tmp_path).write_text("{not json", encoding="utf-8")
    data, error = load_raw(tmp_path)
    assert data == {}
    assert error


def test_unknown_keys_survive_merge(tmp_path):
    save_raw(tmp_path, {"x-custom": {"keep": 1}, "search": {"provider": "tavily"}})
    from app.config import Settings

    merged = merged_for_save(tmp_path, {"search": {"provider": "searxng"}}, Settings(_env_file=None))
    assert merged["x-custom"] == {"keep": 1}
    assert merged["search"]["provider"] == "searxng"


def test_first_save_snapshots_effective_values(tmp_path):
    from app.config import Settings

    settings = Settings(_env_file=None)
    merged = merged_for_save(tmp_path, {"search": {"provider": "duckduckgo"}}, settings)
    assert merged["budget"]["daily_llm_call_limit"] == 45
    assert merged["pipeline"]["max_rounds"] == 3
    assert merged["output"]["language"] == "pt-BR"


def test_snapshot_has_no_secret_values(tmp_path):
    from app.config import Settings

    settings = Settings(_env_file=None, llm_api_key="super-secret", tavily_api_key="also-secret")
    snapshot = snapshot_from_settings(settings)
    assert snapshot["llm"]["api_key_env"] == "LLM_API_KEY"
    assert "super-secret" not in str(snapshot)
    assert "also-secret" not in str(snapshot)


def test_snapshot_never_contains_resolved_endpoint_secrets():
    from app.config import Settings

    settings = Settings(
        _env_file=None,
        stage_endpoints={
            "write": {"base_url": "http://local", "api_key": "local-secret", "api_key_env": "LOCAL_KEY"}
        },
    )
    snapshot = snapshot_from_settings(settings)
    assert "local-secret" not in str(snapshot)
    assert snapshot["llm"]["endpoints"]["write"] == {
        "base_url": "http://local",
        "api_key_env": "LOCAL_KEY",
    }


def test_save_rejects_endpoint_carrying_secret_value(tmp_path):
    with pytest.raises(ConfigError):
        save_raw(
            tmp_path,
            {"llm": {"endpoints": {"write": {"base_url": "x", "api_key": "secret"}}}},
        )
