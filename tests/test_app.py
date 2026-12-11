"""Flask E2E: form → execution → report → history → settings (APP-01..06)."""

from __future__ import annotations

import zipfile
import io

import pytest

from app_helpers import create_run, csrf_from, make_app


@pytest.mark.live
def test_home_shows_form_live_badge_and_budget(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    response = client.get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "LIVE" in html
    assert "OFFLINE" not in html
    assert "Iniciar pesquisa" in html
    assert "Orçamento do dia" in html
    assert "Estou ciente de que isso usa a cota da API" not in html  # no confirmation step
    assert "Abrir o relatório de demonstração" not in html  # no demo report


@pytest.mark.live
def test_create_run_follows_to_execution_and_report(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    run_id = create_run(client, topic="energia solar no Brasil", style="technical")
    page = client.get(f"/runs/{run_id}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Etapas" in html
    assert "Exportação" in html
    assert "Concluída" in html

    report = client.get(f"/runs/{run_id}/report")
    assert report.status_code == 200
    assert report.headers["Content-Security-Policy"].startswith("default-src 'none'")
    body = report.get_data(as_text=True)
    assert 'data-preset="technical"' in body
    assert "Relatório de pesquisa" in body or "RELATÓRIO DE PESQUISA" in body


@pytest.mark.live
def test_downloads_pdf_docx_and_zip(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    run_id = create_run(client)
    pdf = client.get(f"/runs/{run_id}/download/report.pdf")
    assert pdf.status_code == 200
    assert pdf.data.startswith(b"%PDF")
    docx = client.get(f"/runs/{run_id}/download/report.docx")
    assert docx.status_code == 200
    assert docx.data[:2] == b"PK"
    package = client.get(f"/runs/{run_id}/package")
    assert package.status_code == 200
    with zipfile.ZipFile(io.BytesIO(package.data)) as archive:
        names = set(archive.namelist())
    assert {"report.html", "report.md", "report.docx", "report.pdf", "article.md"} <= names


@pytest.mark.live
def test_history_search_open_and_delete(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    first = create_run(client, topic="energia solar residencial")
    second = create_run(client, topic="armazenamento de energia")
    history = client.get("/history")
    assert history.status_code == 200
    assert "energia solar residencial" in history.get_data(as_text=True)

    filtered = client.get("/history?q=armazenamento")
    html = filtered.get_data(as_text=True)
    assert "armazenamento de energia" in html
    assert "energia solar residencial" not in html

    token = csrf_from(client)
    response = client.post(
        f"/runs/{first}/delete",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert client.get(f"/runs/{first}").status_code == 404
    assert client.get(f"/runs/{second}").status_code == 200


@pytest.mark.live
def test_settings_page_is_read_only_and_shows_limits(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    response = client.get("/settings")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "pronto para pesquisar" in html
    assert "APP_MODE" not in html and "ALLOW_LIVE" not in html
    assert "Limite diário de chamadas LLM" in html
    assert "45" in html
    assert "Restantes hoje" in html


def test_scheduler_page_renders_and_accepts_live_test_profile(tmp_path) -> None:
    app = make_app(tmp_path)
    client = app.test_client()
    page = client.get("/schedules")
    assert page.status_code == 200
    assert "Novo agendamento" in page.get_data(as_text=True)

    token = csrf_from(client)
    response = client.post(
        "/schedules",
        data={
            "csrf_token": token,
            "topic": "energia solar",
            "style": "blog",
            "mode": "parallel",
            "language": "pt-BR",
            "include_images": "yes",
            "profile": "live-test",
            "cadence": "daily",
            "at_time": "09:00",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "O agendamento executa apenas no modo offline" not in html
    assert "Agendamento criado: energia solar" in html


@pytest.mark.live
def test_scheduler_creates_and_runs_now(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    token = csrf_from(client)
    created = client.post(
        "/schedules",
        data={
            "csrf_token": token,
            "topic": "energia solar",
            "style": "blog",
            "mode": "parallel",
            "language": "pt-BR",
            "include_images": "yes",
            "profile": "normal",
            "cadence": "daily",
            "at_time": "09:00",
        },
        follow_redirects=True,
    )
    assert created.status_code == 200
    schedules = app.config["SCHEDULE_SERVICE"].store.list()
    assert len(schedules) == 1
    schedule_id = schedules[0].id

    run_now = client.post(
        f"/schedules/{schedule_id}/run",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert run_now.status_code == 302
    run_id = run_now.headers["Location"].rsplit("/", 1)[-1]
    run = app.config["RUN_STORE"].get(run_id)
    assert run is not None and run.status == "completed"
    assert app.config["SCHEDULE_SERVICE"].store.get(schedule_id).last_run_at


@pytest.mark.live
def test_sse_replays_persisted_events_and_closes_on_terminal(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    run_id = create_run(client)
    response = client.get(f"/runs/{run_id}/events", buffered=False)
    assert response.status_code == 200
    assert response.mimetype == "text/event-stream"
    body = b"".join(response.response).decode("utf-8")
    assert "event: progress" in body
    assert '"stage": "scope"' in body
    assert "event: done" in body


def test_incomplete_live_config_refuses_runs_with_reason(tmp_path) -> None:
    """No offline fallback: without model/keys the badge says so and a run is
    refused with the specific reason — nothing is persisted or queued."""
    from app.config import Settings

    app = make_app(tmp_path, settings=Settings(_env_file=None), live=True)
    client = app.test_client()
    home = client.get("/").get_data(as_text=True)
    assert "CONFIGURAÇÃO PENDENTE" in home
    assert "OFFLINE" not in home
    assert "Estou ciente de que isso usa a cota da API" not in home

    token = csrf_from(client)
    refused = client.post(
        "/runs",
        data={"csrf_token": token, "topic": "tema", "style": "blog", "mode": "parallel"},
        follow_redirects=True,
    )
    assert refused.status_code == 200
    assert "LLM_MODEL não definido" in refused.get_data(as_text=True)
    assert app.config["RUN_STORE"].count() == 0

    health = client.get("/api/v1/health").get_json()
    assert health["mode"] == "live" and health["live_ready"] is False


def test_complete_live_config_runs_without_confirmation(tmp_path, monkeypatch) -> None:
    """With model + keys set the run starts straight from the form (no quota
    checkbox); the live builders are monkeypatched so the test avoids the
    network — the LLM one fails with the taxonomy message to prove the live
    path is attempted."""
    from app.config import Settings
    from services.budget import ProviderRequestError

    settings = Settings(
        _env_file=None,
        llm_model="vendor/model",
        llm_api_key="k-llm",
        tavily_api_key="k-tavily",
    )
    app = make_app(tmp_path, settings=settings, live=True)
    client = app.test_client()
    home = client.get("/").get_data(as_text=True)
    assert "LIVE" in home

    def _boom(settings, max_tokens=None, stage=None):
        raise ProviderRequestError("A chave da API foi recusada (401). Verifique LLM_API_KEY no .env.")

    monkeypatch.setattr("app.pipeline.build_live_llm", _boom)
    class _NullSearch:
        def search_web(self, query, max_results=5):
            return []

    monkeypatch.setattr(
        "app.pipeline.build_search", lambda settings: _NullSearch()
    )
    token = csrf_from(client)
    started = client.post(
        "/runs",
        data={
            "csrf_token": token,
            "topic": "tema",
            "style": "blog",
            "mode": "parallel",
            "language": "pt-BR",
            "profile": "normal",
        },
        follow_redirects=False,
    )
    assert started.status_code == 302
    run_id = started.headers["Location"].rsplit("/", 1)[-1]
    run = app.config["RUN_STORE"].get(run_id)
    assert run.status == "failed"
    assert "401" in run.error


@pytest.mark.live
def test_report_menu_targets_resolve(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    client = app.test_client()
    run_id = create_run(client)
    for name in ("report.pdf", "report.docx", "report.md", "report.html"):
        response = client.get(f"/runs/{run_id}/{name}")
        assert response.status_code == 200, name


@pytest.mark.live
def test_live_test_profile_is_honored_end_to_end(tmp_path) -> None:
    import json

    app = make_app(tmp_path, live=True)
    client = app.test_client()
    run_id = create_run(client, topic="energia solar no Brasil", profile="live-test")
    run = app.config["RUN_STORE"].get(run_id)
    assert run.profile == "live-test"
    assert run.mode == "eco"
    assert run.status == "completed"
    plan = json.loads(
        (app.config["DATA_ROOT"] / "runs" / run_id / "plan.json").read_text(encoding="utf-8")
    )
    assert len(plan["outline"]["sections"]) <= 3
    events = app.config["EVENT_STORE"].list(run_id)
    rounds_done = [event for event in events if event.stage == "round" and event.state == "done"]
    assert len(rounds_done) == 1
