"""JSON API v1 contracts (APP-07)."""

from __future__ import annotations

import pytest

from app_helpers import create_run, csrf_from, make_app


@pytest.mark.live
def test_health_reports_mode_and_budget(tmp_path, live_settings) -> None:
    app = make_app(tmp_path, settings=live_settings)
    client = app.test_client()
    payload = client.get("/api/v1/health").get_json()
    assert payload["status"] == "ok"
    assert payload["mode"] == "live"  # the only mode
    assert payload["live_ready"] is True
    assert payload["live_reason"] == "ok"
    assert payload["daily_limit"] == live_settings.daily_llm_call_limit
    assert payload["daily_remaining"] == live_settings.daily_llm_call_limit


def test_health_and_create_run_report_incomplete_live_config(tmp_path) -> None:
    app = make_app(tmp_path)  # hermetic empty configuration
    client = app.test_client()
    payload = client.get("/api/v1/health").get_json()
    assert payload["mode"] == "live" and payload["live_ready"] is False
    assert "LLM_MODEL não definido" in payload["live_reason"]

    token = csrf_from(client)
    response = client.post(
        "/api/v1/runs",
        json={"topic": "energia solar no Brasil"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400
    assert "LLM_MODEL não definido" in response.get_json()["error"]
    assert app.config["RUN_STORE"].count() == 0


def test_csrf_token_endpoint(tmp_path) -> None:
    app = make_app(tmp_path)
    client = app.test_client()
    response = client.get("/api/v1/csrf")
    assert response.status_code == 200
    assert response.get_json()["csrf_token"]


@pytest.mark.live
def test_create_list_detail_events_and_report(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    token = csrf_from(client)
    created = client.post(
        "/api/v1/runs",
        json={"topic": "energia solar no Brasil", "style": "executive", "mode": "eco"},
        headers={"X-CSRF-Token": token},
    )
    assert created.status_code == 202
    run_id = created.get_json()["run"]["id"]

    listed = client.get("/api/v1/runs").get_json()
    assert any(run["id"] == run_id for run in listed["runs"])

    detail = client.get(f"/api/v1/runs/{run_id}")
    assert detail.status_code == 200
    assert detail.get_json()["run"]["status"] == "completed"
    assert "report.html" in detail.get_json()["artifacts"]

    events = client.get(f"/api/v1/runs/{run_id}/events")
    assert events.status_code == 200
    stages = {event["stage"] for event in events.get_json()["events"]}
    assert {"scope", "export"} <= stages

    report = client.get(f"/api/v1/runs/{run_id}/report")
    assert report.status_code == 200
    assert report.headers["Content-Security-Policy"].startswith("default-src 'none'")


def test_api_refuses_invalid_and_unknown(tmp_path) -> None:
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf_from(client)
    invalid = client.post(
        "/api/v1/runs", json={"topic": ""}, headers={"X-CSRF-Token": token}
    )
    assert invalid.status_code == 400
    assert "Informe um tema" in invalid.get_json()["error"]
    assert client.get("/api/v1/runs/nao-existe").status_code == 404
    assert client.get("/api/v1/runs/nao-existe/events").status_code == 404


@pytest.mark.live
def test_cancel_endpoint(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    run_id = create_run(client)
    response = client.post(f"/api/v1/runs/{run_id}/cancel", headers={"X-CSRF-Token": csrf_from(client)})
    assert response.status_code == 202
    assert response.get_json()["status"] == "cancelamento solicitado"
