"""Editable `/settings` contracts (spec §6): save, secrets, recovery, reset."""

from __future__ import annotations

import json

from app_helpers import csrf_from, make_app


def test_get_renders_form_with_provider_choices(tmp_path):
    app = make_app(tmp_path)
    response = app.test_client().get("/settings")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "meridian.json" in body
    for provider in ("duckduckgo", "searxng", "tavily"):
        assert provider in body


def test_post_saves_models_and_provider_and_preserves_snapshot(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    response = client.post(
        "/settings",
        data={
            "csrf_token": csrf_from(client),
            "llm.models.research": "v/strong",
            "llm.models.writing": "v/cheap",
            "search.provider": "duckduckgo",
            "output.language": "pt-BR",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    data = json.loads((tmp_path / "meridian.json").read_text(encoding="utf-8"))
    assert data["llm"]["models"]["research"] == "v/strong"
    assert data["llm"]["models"]["writing"] == "v/cheap"
    assert data["budget"]["daily_llm_call_limit"] == 45  # snapshot, not reset
    assert data["pipeline"]["max_rounds"] == 3
    assert app.config["SETTINGS"].model_for("plan") == "v/strong"


def test_settings_never_renders_secret_values(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "super-secret-value")
    app = make_app(tmp_path, live=True)
    body = app.test_client().get("/settings").get_data(as_text=True)
    assert "super-secret-value" not in body
    assert "LLM_API_KEY" in body  # only the variable name


def test_invalid_provider_does_not_touch_previous_file(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    client.post(
        "/settings",
        data={"csrf_token": csrf_from(client), "search.provider": "tavily"},
    )
    before = (tmp_path / "meridian.json").read_bytes()
    response = client.post(
        "/settings",
        data={"csrf_token": csrf_from(client), "search.provider": "bing"},
    )
    assert response.status_code == 400
    assert (tmp_path / "meridian.json").read_bytes() == before


def test_broken_file_keeps_app_up_and_settings_repairable(tmp_path):
    (tmp_path / "meridian.json").write_text("{invalid", encoding="utf-8")
    app = make_app(tmp_path)
    client = app.test_client()
    assert client.get("/").status_code == 200
    page = client.get("/settings")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "inválid" in body
    assert "/settings/raw" in body
    assert client.get("/settings/raw").status_code == 200
    refused = client.post(
        "/runs",
        data={"csrf_token": csrf_from(client), "topic": "tema", "style": "blog", "mode": "parallel"},
        follow_redirects=True,
    )
    assert "inválid" in refused.get_data(as_text=True)


def test_provider_only_post_preserves_boolean_flags(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    client.post(
        "/settings",
        data={"csrf_token": csrf_from(client), "search.provider": "searxng"},
    )
    data = json.loads((tmp_path / "meridian.json").read_text(encoding="utf-8"))
    assert data["output"]["use_tool_calling"] is True  # not reset by omission
    assert data["output"]["store_reasoning"] is False


def test_output_section_post_applies_checkboxes(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    client.post(
        "/settings",
        data={"csrf_token": csrf_from(client), "output.__present": "1"},
    )
    data = json.loads((tmp_path / "meridian.json").read_text(encoding="utf-8"))
    assert data["output"]["use_tool_calling"] is False  # explicit unchecked


def test_broken_file_badge_is_not_live(tmp_path):
    (tmp_path / "meridian.json").write_text("{invalid", encoding="utf-8")
    app = make_app(tmp_path)
    body = app.test_client().get("/").get_data(as_text=True)
    assert "CONFIGURATION PENDING" in body
    payload = app.test_client().get("/api/v1/health").get_json()
    assert payload["live_ready"] is False
    assert "inválid" in payload["live_reason"]


class _StubRunner:
    def execute(self, context):
        return None


def _stub_factory(settings, data_root):
    return _StubRunner()


def test_include_images_default_comes_from_meridian_json(tmp_path):
    from app.config import load_settings
    from services.configfile import save_raw

    save_raw(tmp_path, {"output": {"include_images": False}})
    app = make_app(
        tmp_path, settings=load_settings(tmp_path), runner_factory=_stub_factory
    )
    client = app.test_client()
    response = client.post(
        "/runs",
        data={"csrf_token": csrf_from(client), "topic": "tema", "style": "blog", "mode": "parallel"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    run_id = response.headers["Location"].rsplit("/", 1)[-1]
    assert app.config["RUN_STORE"].get(run_id).include_images is False


def test_include_images_form_choice_overrides_default(tmp_path):
    from app.config import load_settings
    from services.configfile import save_raw

    save_raw(tmp_path, {"output": {"include_images": False}})
    app = make_app(
        tmp_path, settings=load_settings(tmp_path), runner_factory=_stub_factory
    )
    client = app.test_client()
    response = client.post(
        "/runs",
        data={
            "csrf_token": csrf_from(client),
            "topic": "tema",
            "style": "blog",
            "mode": "parallel",
            "include_images_field": "1",
            "include_images": "yes",
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    run_id = response.headers["Location"].rsplit("/", 1)[-1]
    assert app.config["RUN_STORE"].get(run_id).include_images is True


def test_reset_deletes_file_and_restores_defaults(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    client.post(
        "/settings",
        data={"csrf_token": csrf_from(client), "search.provider": "searxng"},
    )
    assert (tmp_path / "meridian.json").is_file()
    response = client.post(
        "/settings/reset", data={"csrf_token": csrf_from(client)}, follow_redirects=True
    )
    assert response.status_code == 200
    assert not (tmp_path / "meridian.json").exists()
    assert app.config["SETTINGS"].search_provider == "duckduckgo"

def test_checkboxes_only_accept_truthy_tokens(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    response = client.post(
        "/settings",
        data={
            "csrf_token": csrf_from(client),
            "output.__present": "1",
            "output.use_tool_calling": "false",
            "output.show_thinking": "0",
            "output.store_reasoning": "on",
            "output.include_images": "yes",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    data = json.loads((tmp_path / "meridian.json").read_text(encoding="utf-8"))
    assert data["output"]["use_tool_calling"] is False
    assert data["output"]["show_thinking"] is False
    assert data["output"]["store_reasoning"] is True
    assert data["output"]["include_images"] is True


def test_integer_fields_below_schema_minimum_are_rejected(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf_from(client)
    for path in (
        "budget.daily_llm_call_limit",
        "budget.requests_per_minute",
        "pipeline.max_rounds",
        "search.duckduckgo.max_results",
        "search.tavily.max_results",
    ):
        response = client.post(
            "/settings",
            data={"csrf_token": token, path: "0"},
        )
        assert response.status_code == 400, path
        assert not (tmp_path / "meridian.json").exists(), path
    # Zero stays valid for the per-run caps (0 = unset).
    response = client.post(
        "/settings",
        data={
            "csrf_token": token,
            "budget.max_llm_calls": "0",
            "budget.max_search_calls": "0",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    data = json.loads((tmp_path / "meridian.json").read_text(encoding="utf-8"))
    assert data["budget"]["max_llm_calls"] == 0
    assert data["budget"]["max_search_calls"] == 0


def test_partial_file_renders_effective_defaults_on_get_and_error(tmp_path):
    (tmp_path / "meridian.json").write_text(
        json.dumps({"output": {"store_reasoning": True}}), encoding="utf-8"
    )
    app = make_app(tmp_path)
    client = app.test_client()
    body = client.get("/settings").get_data(as_text=True)
    assert 'name="output.show_thinking" value="1" checked' in body
    assert 'name="output.store_reasoning" value="1" checked' in body

    token = csrf_from(client)
    error = client.post(
        "/settings",
        data={"csrf_token": token, "search.provider": "bing"},
    )
    assert error.status_code == 400
    error_body = error.get_data(as_text=True)
    assert 'name="output.show_thinking" value="1" checked' in error_body


def test_custom_output_language_is_selectable_on_home_and_scheduler(tmp_path):
    from app.config import load_settings

    (tmp_path / "meridian.json").write_text(
        json.dumps({"output": {"language": "fr"}}), encoding="utf-8"
    )
    app = make_app(tmp_path, settings=load_settings(tmp_path))
    client = app.test_client()
    home = client.get("/").get_data(as_text=True)
    assert 'value="fr" selected' in home
    scheduler = client.get("/schedules").get_data(as_text=True)
    assert 'value="fr" selected' in scheduler


def test_image_toggles_warn_that_a_multimodal_model_is_required(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    for path in ("/", "/settings", "/schedules"):
        body = client.get(path).get_data(as_text=True)
        assert "multimodal" in body.lower(), path
        assert "vision-capable" in body.lower(), path
