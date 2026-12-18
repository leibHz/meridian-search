"""Security posture E2E (APP-09/APP-10)."""

from __future__ import annotations

import pytest

from app_helpers import create_run, csrf_from, make_app


def test_missing_csrf_refuses_write(tmp_path) -> None:
    app = make_app(tmp_path)
    client = app.test_client()
    response = client.post("/runs", data={"topic": "tema"})
    assert response.status_code == 400
    assert "session expired" in response.get_data(as_text=True)


def test_wrong_csrf_refuses_write(tmp_path) -> None:
    app = make_app(tmp_path)
    client = app.test_client()
    response = client.post(
        "/runs", data={"csrf_token": "forjado", "topic": "tema"}
    )
    assert response.status_code == 400


@pytest.mark.live
def test_app_token_gates_api_and_writes(tmp_path, live_settings) -> None:
    app = make_app(
        tmp_path,
        settings=live_settings.model_copy(update={"app_token": "segredo"}),
        synchronous=False,
    )
    client = app.test_client()
    assert client.get("/api/v1/health").status_code == 401
    assert client.get("/api/v1/health", headers={"X-App-Token": "errado"}).status_code == 401
    assert client.get("/api/v1/health", headers={"X-App-Token": "segredo"}).status_code == 200

    token = csrf_from(client)
    refused = client.post(
        "/runs", data={"csrf_token": token, "topic": "tema", "style": "blog", "mode": "parallel"}
    )
    assert refused.status_code == 401
    allowed = client.post(
        "/runs",
        data={"csrf_token": token, "topic": "tema", "style": "blog", "mode": "parallel"},
        headers={"X-App-Token": "segredo"},
        follow_redirects=False,
    )
    assert allowed.status_code == 302
    app.config["JOB_RUNNER"].shutdown()


@pytest.mark.live
def test_security_headers_and_report_csp(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    home = client.get("/")
    assert home.headers["X-Content-Type-Options"] == "nosniff"
    assert home.headers["X-Frame-Options"] == "DENY"
    assert home.headers["Referrer-Policy"] == "no-referrer"
    assert "default-src 'self'" in home.headers["Content-Security-Policy"]

    run_id = create_run(client)
    report = client.get(f"/runs/{run_id}/report")
    assert report.headers["Content-Security-Policy"].startswith("default-src 'none'")
    assert "frame-ancestors 'none'" in report.headers["Content-Security-Policy"]


@pytest.mark.live
def test_download_is_confined_to_the_run_folder(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    run_id = create_run(client)
    traversal = client.get(f"/runs/{run_id}/download/..%2F..%2Fetc%2Fpasswd")
    assert traversal.status_code == 404
    unknown = client.get(f"/runs/{run_id}/download/nao-existe.txt")
    assert unknown.status_code == 404
    invalid_run = client.get("/runs/nao-existe/report")
    assert invalid_run.status_code == 404


def test_rate_limit_on_run_creation(tmp_path) -> None:
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf_from(client)
    statuses = []
    for _ in range(11):
        response = client.post(
            "/runs", data={"csrf_token": token, "topic": ""}
        )
        statuses.append(response.status_code)
    assert 429 in statuses
    assert statuses[-1] == 429


def test_request_body_limit(tmp_path) -> None:
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf_from(client)
    response = client.post(
        "/runs",
        data={"csrf_token": token, "topic": "x" * 2_000_000, "style": "blog", "mode": "parallel"},
    )
    assert response.status_code == 413
