"""JSON API v1 — the programmatic surface (APP-07).

Thin controllers over the same JobRunner/model layer the browser uses. Every
write requires the same CSRF/APP_TOKEN posture as the forms (enforced in the
application factory's before_request). Errors are JSON with a direct
message (DSGN-07): what happened and what to do.
"""

from __future__ import annotations

from datetime import date

from flask import Blueprint, current_app, jsonify, request, send_from_directory
from werkzeug.exceptions import NotFound

from app.db import get_counters
from app.jobs import RunSpec
from app.security import REPORT_CSP, confined_run_dir

api_bp = Blueprint("api", __name__, url_prefix="/api/v1")


def _json_error(message: str, status: int):
    return jsonify({"error": message}), status


@api_bp.get("/health")
def health():
    settings = current_app.config["SETTINGS"]
    used, _search = get_counters(
        current_app.config["DATA_ROOT"] / "app.db", date.today().isoformat()
    )
    live_ready, live_reason = current_app.config["JOB_RUNNER"].live_state()
    return jsonify(
        {
            "status": "ok",
            "mode": "live",
            "live_ready": live_ready,
            "live_reason": live_reason,
            "daily_limit": settings.daily_llm_call_limit,
            "daily_remaining": max(settings.daily_llm_call_limit - used, 0),
            "version": "1.0",
        }
    )


@api_bp.get("/csrf")
def csrf_token():
    from flask import session

    from app.security import get_csrf_token

    return jsonify({"csrf_token": get_csrf_token(), "session": bool(session)})


@api_bp.post("/runs")
def create_run():
    payload = request.get_json(silent=True) or {}
    profile = str(payload.get("profile", "normal"))
    spec = RunSpec(
        topic=str(payload.get("topic", "")),
        style=str(payload.get("style", "blog")),
        mode=str(payload.get("mode", "parallel")),
        language=str(
            payload.get("language")
            or current_app.config["SETTINGS"].output_language
            or "pt-BR"
        ),
        include_images=bool(
            payload.get(
                "include_images",
                getattr(current_app.config["SETTINGS"], "include_images", True),
            )
        ),
        profile=profile,
    )
    try:
        run = current_app.config["JOB_RUNNER"].submit(spec)
    except ValueError as error:
        return _json_error(str(error), 400)
    return jsonify({"run": run.to_dict()}), 202


@api_bp.get("/runs")
def list_runs():
    search = request.args.get("q", "").strip()
    runs = current_app.config["RUN_STORE"].list(search=search, limit=100)
    return jsonify({"runs": [run.to_dict() for run in runs]})


@api_bp.get("/runs/<run_id>")
def run_detail(run_id: str):
    run = current_app.config["RUN_STORE"].get(run_id)
    if run is None:
        return _json_error("run not found", 404)
    events = current_app.config["EVENT_STORE"].list(run_id)
    return jsonify(
        {
            "run": run.to_dict(),
            "events": [event.to_dict() for event in events],
            "artifacts": sorted(
                path.name
                for path in (current_app.config["DATA_ROOT"] / "runs" / run_id).glob("*")
                if path.is_file()
            ),
        }
    )


@api_bp.get("/runs/<run_id>/report")
def run_report(run_id: str):
    run = current_app.config["RUN_STORE"].get(run_id)
    if run is None:
        return _json_error("run not found", 404)
    run_dir = confined_run_dir(current_app.config["DATA_ROOT"], run_id)
    report_path = run_dir / "report.html"
    if not report_path.is_file():
        from services.report import render_report_from_run

        report_path.write_text(
            render_report_from_run(
                run_dir, preset=run.style, language=run.language
            ), encoding="utf-8"
        )
    response = send_from_directory(run_dir, "report.html", mimetype="text/html")
    response.headers["Content-Security-Policy"] = REPORT_CSP
    return response


@api_bp.post("/runs/<run_id>/cancel")
def cancel_run(run_id: str):
    runner = current_app.config["JOB_RUNNER"]
    if not runner.cancel(run_id):
        return _json_error("run not found", 404)
    return jsonify({"status": "cancellation requested"}), 202


@api_bp.get("/runs/<run_id>/events")
def run_events(run_id: str):
    run = current_app.config["RUN_STORE"].get(run_id)
    if run is None:
        return _json_error("run not found", 404)
    try:
        after = int(request.args.get("after", 0) or 0)
    except (TypeError, ValueError):
        return _json_error("invalid after parameter", 400)
    if after < 0:
        return _json_error("invalid after parameter", 400)
    events = current_app.config["EVENT_STORE"].list(run_id, after=after)
    return jsonify(
        {
            "run": run.to_dict(),
            "events": [event.to_dict() for event in events],
            "last_seq": events[-1].seq if events else after,
        }
    )
