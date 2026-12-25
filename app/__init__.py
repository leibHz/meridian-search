"""Application factory — Flask wiring for the local app (APP-11).

`create_app` is the composition root: it owns settings, the SQLite run/event
stores, the one-worker JobRunner and the APScheduler service, then registers
the three thin blueprints (web, API, scheduler). Controllers never see the
pipeline internals; models own persistence; services own research.

Security posture (APP-09) is installed HERE, once, so no blueprint can forget
it: APP_TOKEN on writes/API, per-session CSRF, a sliding-window rate limit on
run-creating routes, and security headers on every response (the report page
replaces the CSP with its own inline-only policy).

The app runs in live mode only (real LLM + real web search, configured in
`.env`). `runner_factory` is the single test seam: it replaces the real
PipelineRunner with one built on scripted providers.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, url_for

from app.config import Settings
from app.db import ensure_tables
from app.jobs import JobRunner
from app.models.event import EventStore
from app.models.run import RunStore
from app.pipeline import PipelineRunner
from app.security import (
    DEFAULT_CSP,
    SECURITY_HEADERS,
    AppRateLimiter,
    app_token_valid,
    get_csrf_token,
    is_write_request,
    validate_csrf,
)
from app.views.api import api_bp
from app.views.scheduler import scheduler_bp
from app.views.web import web_bp
from services.scheduling import ScheduleService, ScheduleStore
from services.streaming import StreamHub


def create_app(
    settings: Settings | None = None,
    *,
    data_root: Path | str | None = None,
    db_path: Path | str | None = None,
    config_root: Path | str | None = None,
    runner_factory: Callable[..., PipelineRunner] | None = None,
    synchronous: bool = False,
) -> Flask:
    """Build the Flask app (one process, one worker, one owner)."""
    from app.config import load_settings
    from services.configfile import load_raw

    config_root = Path(config_root or Path.cwd())
    settings = settings or load_settings(config_root)
    data_root = Path(data_root or "data")
    db_path = Path(db_path or (data_root / "app.db"))
    ensure_tables(db_path)

    app = Flask(__name__, template_folder="templates", static_folder="static")
    # SECRET_KEY: the owner may set it in .env; zero-config first launch gets
    # an ephemeral per-process key (CSRF still works within the process).
    app.config["SECRET_KEY"] = settings.secret_key or secrets.token_hex(32)
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024  # request/topic size limit
    app.jinja_env.globals["csrf_token"] = get_csrf_token
    app.jinja_env.filters["status_label"] = _status_label
    app.jinja_env.filters["stage_label"] = _stage_label
    app.jinja_env.filters["state_label"] = _state_label
    app.jinja_env.filters["duration_label"] = _duration_label
    app.config["SETTINGS"] = settings
    app.config["CONFIG_ROOT"] = config_root
    _config_data, config_error = load_raw(config_root)
    app.config["CONFIG_ERROR"] = config_error
    app.config["DATA_ROOT"] = data_root
    app.config["DB_PATH"] = db_path
    app.config["RUN_STORE"] = RunStore(db_path)
    app.config["EVENT_STORE"] = EventStore(db_path)
    app.config["STREAM_HUB"] = StreamHub()

    # A previous process may have died mid-run. Its queue is gone with it, so
    # close those rows honestly instead of leaving them "running" forever.
    interrupted_reason = (
        "Run interrupted: the application stopped before this run finished."
    )
    for interrupted_id in app.config["RUN_STORE"].mark_unfinished_failed(
        interrupted_reason
    ):
        app.config["EVENT_STORE"].append(
            interrupted_id, "run", "failed", message=interrupted_reason
        )

    job_runner = JobRunner(
        settings=settings,
        data_root=data_root,
        db_path=db_path,
        runner_factory=runner_factory,
        synchronous=synchronous,
        config_root=config_root,
        stream_hub=app.config["STREAM_HUB"],
    )
    app.config["JOB_RUNNER"] = job_runner
    job_runner.config_error = config_error
    app.extensions["job_runner"] = job_runner
    app.config["SCHEDULE_SERVICE"] = ScheduleService(
        store=ScheduleStore(db_path), job_runner=job_runner, settings=settings
    )

    app.register_blueprint(web_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(scheduler_bp)

    limiter = AppRateLimiter(limit=10, window=60)

    @app.before_request
    def _security_gate():  # noqa: ANN202
        path = request.path
        # Checked on every request (not only writes) so a valid ?token= on a
        # normal page load authenticates the browser session once. The local
        # auth button is exempt from APP_TOKEN (it IS the login), but still
        # requires CSRF below.
        token_ok = app_token_valid(app.config["SETTINGS"])
        if (
            (is_write_request() or path.startswith("/api/"))
            and path != "/auth/local"
            and not token_ok
        ):
            if path.startswith("/api/"):
                return jsonify({"error": "Missing or invalid APP_TOKEN."}), 401
            return render_template(
                "error.html",
                message="Missing or invalid APP_TOKEN. Open the app with ?token=YOUR_TOKEN (value of APP_TOKEN in .env) or send the X-App-Token header.",
                status=401,
            ), 401
        if request.method == "POST" and (
            path in ("/runs", "/api/v1/runs", "/schedules")
            or path.endswith("/run")
        ):
            key = request.remote_addr or "local"
            if not limiter.allow(key):
                retry = limiter.retry_after(key)
                message = (
                    "Too many runs in a short time. Wait "
                    f"{retry} seconds and try again."
                )
                if path.startswith("/api/"):
                    return jsonify({"error": message}), 429
                return render_template("error.html", message=message, status=429), 429
        if is_write_request() and not validate_csrf():
            if path.startswith("/api/"):
                return jsonify(
                    {
                        "error": "Missing or invalid CSRF token. "
                        "Get a token at /api/v1/csrf."
                    }
                ), 400
            return render_template(
                "error.html",
                message="Your session expired. Reload the page and try again.",
                status=400,
            ), 400
        return None

    @app.after_request
    def _security_headers(response):  # noqa: ANN001
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        response.headers.setdefault("Content-Security-Policy", DEFAULT_CSP)
        return response

    return app


_STATUS_LABELS = {
    "pending": "queued",
    "running": "running",
    "completed": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
}

_STAGE_LABELS = {
    "scope": "Scope",
    "interview": "Interviews",
    "plan": "Plan",
    "round": "Rounds",
    "review": "Review",
    "write": "Writing",
    "polish": "Polish",
    "verify": "Verification",
    "export": "Export",
    "run": "Run",
}

_STATE_LABELS = {
    "pending": "queued",
    "running": "running",
    "done": "completed",
    "completed": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
}


def _status_label(value: str) -> str:
    return _STATUS_LABELS.get(str(value), str(value))


def _stage_label(value: str) -> str:
    return _STAGE_LABELS.get(str(value), str(value))


def _state_label(value: str) -> str:
    return _STATE_LABELS.get(str(value), str(value))


def _duration_label(value: int | None) -> str:
    from services.report import format_duration

    if not value:
        return "—"
    return format_duration(int(value))
