"""Web blueprints — the browser experience (APP-01..APP-06).

Controllers are THIN: they validate input, call the JobRunner/model layer and
render a template — no business rules, no formatters (APP-11). Models own
persistence; services own the research; this module owns HTTP only.
"""

from __future__ import annotations

import io
import json
import logging
import shutil
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

from flask import (
    Blueprint,
    Response,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    stream_with_context,
    url_for,
)
from werkzeug.exceptions import NotFound

from app.db import get_counters
from app.jobs import TERMINAL_STATUSES, RunSpec
from app.security import (
    REPORT_CSP,
    confined_run_dir,
    safe_download_name,
)
from core.meridian import ConfigError
from core.trace import STAGES
from services.configfile import (
    config_path,
    load_raw,
    merged_for_save,
    save_raw,
    snapshot_from_settings,
)
from services.report import render_report_from_run
from app.views.settings_form import flatten, parse_form

web_bp = Blueprint("web", __name__)

logger = logging.getLogger(__name__)

# The seven UI steps the execution page shows, mapped onto the locked D-15
# pipeline stages (APP-02). Rounds absorb the reviewer stage; writing absorbs
# polish — the user sees the workflow, not the internal stage tags.
UI_STEPS = (
    ("Escopo", ("scope",)),
    ("Entrevistas", ("interview",)),
    ("Plano", ("plan",)),
    ("Rodadas", ("round", "review")),
    ("Redação", ("write", "polish")),
    ("Verificação", ("verify",)),
    ("Exportação", ("export",)),
)


@web_bp.app_context_processor
def inject_globals():
    """Every page gets the configuration badge state and the working name."""
    from app.security import app_token_authenticated

    live_ready, live_reason = _live_state()
    return {
        "live_ready": live_ready,
        "live_reason": live_reason,
        "app_name": "Meridian Search",
        "app_token_missing": not app_token_authenticated(_settings()),
    }


def _settings():
    return current_app.config["SETTINGS"]


def _data_root() -> Path:
    return Path(current_app.config["DATA_ROOT"])


def _run_store():
    return current_app.config["RUN_STORE"]


def _event_store():
    return current_app.config["EVENT_STORE"]


def _job_runner():
    return current_app.config["JOB_RUNNER"]


def _daily_remaining() -> tuple[int, int]:
    settings = _settings()
    used, _search = get_counters(_data_root() / "app.db", date.today().isoformat())
    return max(int(settings.daily_llm_call_limit) - int(used), 0), int(used)


def _live_state() -> tuple[bool, str]:
    return _job_runner().live_state()


def _step_view(events) -> list[dict]:
    """Collapse the event stream into the seven UI steps with their states."""
    steps: list[dict] = []
    for name, stage_tags in UI_STEPS:
        state = "pending"
        cause = ""
        for event in events:
            if event.stage not in stage_tags:
                continue
            if event.state == "failed":
                state = "failed"
                cause = event.message or "etapa falhou — veja o registro"
            elif event.state == "running" and state not in ("failed", "done"):
                state = "running"
            elif event.state == "done" and state != "failed":
                state = "done"
        steps.append({"name": name, "state": state, "cause": cause})
    return steps


# ---------- home ----------


@web_bp.get("/")
def index():
    runs = _run_store().list(limit=6)
    remaining, used = _daily_remaining()
    return render_template(
        "index.html",
        runs=runs,
        remaining=remaining,
        used=used,
        daily_limit=_settings().daily_llm_call_limit,
        output_language=_settings().output_language,
        include_images=getattr(_settings(), "include_images", True),
        styles=("blog", "technical", "executive"),
        profiles=("normal", "live-test"),
    )


@web_bp.post("/runs")
def create_run():
    form = request.form
    profile = form.get("profile", "normal")
    topic = form.get("topic", "").strip()
    language = (form.get("language") or _settings().output_language or "pt-BR").strip()
    spec = RunSpec(
        topic=topic,
        style=form.get("style", "blog"),
        mode=form.get("mode", "parallel"),
        language=language,
        include_images=(
            form.get("include_images") == "yes"
            if "include_images_field" in form
            else getattr(_settings(), "include_images", True)
        ),
        profile=profile,
    )
    try:
        run = _job_runner().submit(spec)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("web.index"))
    return redirect(url_for("web.run_page", run_id=run.id))


# ---------- execution ----------


@web_bp.get("/runs/<run_id>")
def run_page(run_id: str):
    run = _run_store().get(run_id)
    if run is None:
        raise NotFound("execução não encontrada")
    events = _event_store().list(run_id)
    steps = _step_view(events)
    counters = next(
        (event.counters for event in reversed(events) if event.counters),
        {},
    )
    return render_template(
        "run.html",
        run=run,
        steps=steps,
        counters=counters,
        events=events,
    )


@web_bp.post("/runs/<run_id>/cancel")
def cancel_run(run_id: str):
    run = _run_store().get(run_id)
    if run is None:
        raise NotFound("execução não encontrada")
    _job_runner().cancel(run_id)
    flash("Cancelamento solicitado. A execução para na próxima fronteira de etapa.", "info")
    return redirect(url_for("web.run_page", run_id=run_id))


@web_bp.get("/runs/<run_id>/events")
def run_events(run_id: str):
    run = _run_store().get(run_id)
    if run is None:
        raise NotFound("execução não encontrada")
    store = _event_store()
    run_store = _run_store()

    @stream_with_context
    def stream():
        last = int(request.args.get("after", 0) or 0)
        while True:
            batch = store.list(run_id, after=last)
            for event in batch:
                last = event.seq
                payload = json.dumps(event.to_dict(), ensure_ascii=False)
                yield f"id: {event.seq}\nevent: progress\ndata: {payload}\n\n"
            current = run_store.get(run_id)
            if current is not None and current.status in TERMINAL_STATUSES:
                yield "event: done\ndata: {}\n\n"
                return
            if not batch:
                yield ": ping\n\n"
            time.sleep(0.4)

    return Response(
        stream(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------- report + downloads ----------


@web_bp.get("/runs/<run_id>/report")
def report_page(run_id: str):
    run = _run_store().get(run_id)
    if run is None:
        raise NotFound("execução não encontrada")
    run_dir = confined_run_dir(_data_root(), run_id)
    report_path = run_dir / "report.html"
    if not report_path.is_file():
        # A cancelled/failed run may stop before the export stage: render the
        # best partial on demand so the page is never a dead end.
        html = render_report_from_run(
            run_dir, preset=run.style, language=run.language
        )
        report_path.write_text(html, encoding="utf-8")
    response = send_from_directory(
        run_dir,
        "report.html",
        mimetype="text/html",
        as_attachment=False,
    )
    response.headers["Content-Security-Policy"] = REPORT_CSP
    response.headers["X-Frame-Options"] = "DENY"
    return response


@web_bp.get("/runs/<run_id>/download/<path:name>")
def download(run_id: str, name: str):
    run = _run_store().get(run_id)
    if run is None:
        raise NotFound("execução não encontrada")
    run_dir = confined_run_dir(_data_root(), run_id)
    try:
        safe_download_name(name)
    except ValueError as error:
        raise NotFound("artefato não encontrado") from error
    target = run_dir / name
    if not target.is_file():
        raise NotFound("artefato não encontrado")
    return send_from_directory(run_dir, name, as_attachment=True)


def _artifact_response(run_id: str, name: str):
    """Serve one allow-listed sibling artifact (the report menu's targets)."""
    run = _run_store().get(run_id)
    if run is None:
        raise NotFound("execução não encontrada")
    run_dir = confined_run_dir(_data_root(), run_id)
    safe_download_name(name)
    if not (run_dir / name).is_file():
        raise NotFound("artefato não encontrado")
    return send_from_directory(run_dir, name, as_attachment=True)


@web_bp.get("/runs/<run_id>/report.pdf")
def report_pdf(run_id: str):
    return _artifact_response(run_id, "report.pdf")


@web_bp.get("/runs/<run_id>/report.docx")
def report_docx(run_id: str):
    return _artifact_response(run_id, "report.docx")


@web_bp.get("/runs/<run_id>/report.md")
def report_md(run_id: str):
    return _artifact_response(run_id, "report.md")


@web_bp.get("/runs/<run_id>/report.html")
def report_html_download(run_id: str):
    return _artifact_response(run_id, "report.html")


@web_bp.get("/runs/<run_id>/package")
def download_package(run_id: str):
    run = _run_store().get(run_id)
    if run is None:
        raise NotFound("execução não encontrada")
    run_dir = confined_run_dir(_data_root(), run_id)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(run_dir.rglob("*")):
            if path.is_file() and not path.name.endswith(".tmp"):
                archive.write(path, arcname=path.relative_to(run_dir))
    buffer.seek(0)
    return send_file(
        buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"meridian-{run_id}.zip",
    )


# ---------- history ----------


@web_bp.get("/history")
def history():
    query = request.args.get("q", "").strip()
    runs = _run_store().list(search=query, limit=100)
    for run in runs:
        run_dir = confined_run_dir(_data_root(), run.id)
        run.duration_ms = _duration_ms(run_dir)
    return render_template("history.html", runs=runs, query=query)


def _duration_ms(run_dir: Path) -> int:
    """Sum the run's trace event durations (best-effort, 0 when absent)."""
    from services.report import read_trace_events

    try:
        return sum(int(event.get("duration_ms") or 0) for event in read_trace_events(run_dir))
    except Exception:
        return 0


@web_bp.post("/runs/<run_id>/delete")
def delete_run(run_id: str):
    run = _run_store().get(run_id)
    if run is None:
        raise NotFound("execução não encontrada")
    run_dir = confined_run_dir(_data_root(), run_id)
    _run_store().delete(run_id)
    _event_store().delete(run_id)
    if run_dir.is_dir():
        shutil.rmtree(run_dir, ignore_errors=True)
    flash("Execução excluída.", "info")
    return redirect(url_for("web.history"))


# ---------- settings ----------


def _config_root() -> Path:
    return Path(current_app.config["CONFIG_ROOT"])


def _reload_settings() -> None:
    """Apply a saved meridian.json to the app and the job runner."""
    from app.config import load_settings

    settings = load_settings(_config_root())
    current_app.config["SETTINGS"] = settings
    _job_runner().settings = settings
    _data, error = load_raw(_config_root())
    current_app.config["CONFIG_ERROR"] = error
    _job_runner().config_error = error


def _secret_status(data: dict) -> dict[str, bool]:
    """For each `*_env` reference: does the variable resolve (never the value)?"""
    import os

    from core.meridian import read_dotenv, resolve_secret

    dotenv = read_dotenv(_config_root() / ".env")
    status: dict[str, bool] = {}
    for path, value in flatten(data).items():
        if path.endswith("_env") and isinstance(value, str) and value:
            status[value] = bool(
                resolve_secret(value, environ=os.environ, dotenv=dotenv)
            )
    return status


@web_bp.post("/auth/local")
def authenticate_local():
    """Authenticate this browser with the APP_TOKEN from the environment.

    No secret is echoed to the page: the server compares nothing, it simply
    marks the signed session as authenticated. Only loopback clients can use
    it, and the request still needs a valid CSRF token.
    """
    from app.security import remember_app_token

    settings = _settings()
    target = url_for("web.settings_page", token=request.args.get("token"))
    if not getattr(settings, "app_token", ""):
        flash("APP_TOKEN não está configurado — nenhuma autenticação é necessária.", "info")
        return redirect(target)
    if (request.remote_addr or "") not in ("127.0.0.1", "::1"):
        return (
            render_template(
                "error.html",
                message="A autenticação local só é permitida a partir de 127.0.0.1.",
                status=403,
            ),
            403,
        )
    remember_app_token(settings)
    logger.info("navegador autenticado localmente (%s)", request.remote_addr)
    flash("Navegador autenticado para esta sessão.", "info")
    return redirect(target)


@web_bp.get("/settings")
def settings_page():
    settings = _settings()
    remaining, used = _daily_remaining()
    data, error = load_raw(_config_root())
    if not data and not error:
        data = snapshot_from_settings(settings)
    return render_template(
        "settings.html",
        settings=settings,
        remaining=remaining,
        used=used,
        values=flatten(data),
        config_error=error or current_app.config.get("CONFIG_ERROR"),
        secret_status=_secret_status(data),
    )


@web_bp.post("/settings")
def settings_save():
    try:
        form_data = parse_form(request.form)
        merged = merged_for_save(_config_root(), form_data, _settings())
        save_raw(_config_root(), merged)
    except (ConfigError, ValueError) as error:
        problems = getattr(error, "problems", None) or [str(error)]
        for problem in problems:
            flash(problem, "error")
        logger.warning("meridian.json rejeitado: %s", "; ".join(problems))
        data, _error = load_raw(_config_root())
        remaining, used = _daily_remaining()
        return (
            render_template(
                "settings.html",
                settings=_settings(),
                remaining=remaining,
                used=used,
                values=flatten(data or snapshot_from_settings(_settings())),
                config_error="Não foi possível salvar: revise os campos destacados.",
                secret_status=_secret_status(data),
            ),
            400,
        )
    _reload_settings()
    logger.info("meridian.json salvo em %s", config_path(_config_root()))
    flash("Configurações salvas em meridian.json.", "info")
    return redirect(url_for("web.settings_page", token=request.args.get("token")))


def _webhook_url_from_form() -> str:
    """The URL typed in the form wins; otherwise the saved value is used."""
    typed = str(request.form.get("integrations.webhook_url", "") or "").strip()
    return typed or str(getattr(_settings(), "webhook_url", "") or "").strip()


@web_bp.post("/settings/test-webhook")
def settings_test_webhook():
    """Deliver one test payload to the configured webhook (no save)."""
    url = _webhook_url_from_form()
    if not url:
        flash("Informe a URL do webhook antes de testar.", "error")
        return redirect(url_for("web.settings_page", token=request.args.get("token")))
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        flash(
            "A URL do webhook precisa começar com http:// ou https:// e ter um host.",
            "error",
        )
        return redirect(url_for("web.settings_page", token=request.args.get("token")))

    payload = json.dumps(
        {
            "event": "webhook.test",
            "run_id": None,
            "status": "test",
            "topic": "Teste de entrega do Meridian Search",
            "sent_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request_obj = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request_obj, timeout=5) as response:  # noqa: S310
            status = response.status
            response.read()
    except Exception as error:  # noqa: BLE001 — every failure is shown to the owner
        logger.warning("webhook de teste falhou em %s: %s", url, error)
        flash(f"Falha ao entregar o webhook: {error}", "error")
    else:
        logger.info("webhook de teste entregue em %s (HTTP %s)", url, status)
        flash(f"Webhook respondeu HTTP {status}. Veja o payload em logs/webhook/.", "info")
    return redirect(url_for("web.settings_page", token=request.args.get("token")))


@web_bp.get("/settings/raw")
def settings_raw():
    path = config_path(_config_root())
    if not path.is_file():
        raise NotFound
    return send_file(path, as_attachment=True, download_name="meridian.json")


@web_bp.post("/settings/reset")
def settings_reset():
    config_path(_config_root()).unlink(missing_ok=True)
    _reload_settings()
    flash("meridian.json removido; configuração voltou aos padrões.", "info")
    return redirect(url_for("web.settings_page", token=request.args.get("token")))
