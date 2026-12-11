"""`meridian.json` schema + pure loader contracts (spec §1/§2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.meridian import (
    SEARCH_PROVIDERS,
    ConfigError,
    load_meridian,
    read_dotenv,
    resolve_secret,
    validate_meridian,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_absent_file_is_empty_config(tmp_path):
    assert load_meridian(tmp_path / "meridian.json") == {}


def test_missing_keys_are_undefined_not_errors(tmp_path):
    path = tmp_path / "meridian.json"
    path.write_text('{"llm": {}}', encoding="utf-8")
    assert load_meridian(path) == {"llm": {}}


def test_invalid_json_raises_config_error(tmp_path):
    path = tmp_path / "meridian.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_meridian(path)


def test_unknown_provider_is_rejected():
    assert validate_meridian({"search": {"provider": "bing"}})


def test_known_providers_are_accepted():
    for provider in SEARCH_PROVIDERS:
        assert validate_meridian({"search": {"provider": provider}}) == []


def test_wrong_type_is_rejected():
    assert validate_meridian({"search": {"provider": 42}})
    assert validate_meridian({"pipeline": {"max_rounds": "three"}})


def test_secret_resolution_order_and_absence():
    assert resolve_secret("K", environ={"K": "machine"}, dotenv={"K": "file"}) == "machine"
    assert resolve_secret("K", environ={}, dotenv={"K": "file"}) == "file"
    assert resolve_secret("K", environ={}, dotenv={}) is None
    assert resolve_secret(None, environ={}, dotenv={}) is None


def test_read_dotenv_parses_comments_quotes_and_blanks(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "# comment\n\nLLM_API_KEY=abc\nQUOTED=\"a b c\"\nSINGLE='x'\nEMPTY=\n",
        encoding="utf-8",
    )
    data = read_dotenv(path)
    assert data["LLM_API_KEY"] == "abc"
    assert data["QUOTED"] == "a b c"
    assert data["SINGLE"] == "x"
    assert data["EMPTY"] == ""


def test_read_dotenv_absent_file_is_empty(tmp_path):
    assert read_dotenv(tmp_path / ".env") == {}


def test_schema_covers_every_settings_form_field():
    import json

    from app.views.settings_form import BOOL_FIELDS, INT_FIELDS, SELECT_FIELDS, TEXT_FIELDS
    from core.meridian import SCHEMA_PATH

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    for path in (*TEXT_FIELDS, *INT_FIELDS, *BOOL_FIELDS, *SELECT_FIELDS):
        node = schema
        for part in path.split("."):
            props = node.get("properties", {})
            if part in props:
                node = props[part]
                continue
            # Free-form objects (stage names, override keys) accept any key.
            assert node.get("additionalProperties"), f"schema lacks {path}"
            break


def test_docs_cover_every_search_provider():
    doc = (REPO_ROOT / "docs" / "meridian-json.md").read_text(encoding="utf-8")
    for provider in SEARCH_PROVIDERS:
        assert provider in doc
