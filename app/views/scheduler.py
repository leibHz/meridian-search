"""Scheduling blueprint — the recurring-topics page (APP-08)."""

from __future__ import annotations

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from werkzeug.exceptions import NotFound

from services.scheduling import CADENCES, WEEKDAYS

scheduler_bp = Blueprint("scheduler", __name__)


def _service():
    return current_app.config["SCHEDULE_SERVICE"]


@scheduler_bp.get("/schedules")
def schedules():
    live_ready, live_reason = current_app.config["JOB_RUNNER"].live_state()
    return render_template(
        "scheduler.html",
        schedules=_service().store.list(),
        cadences=CADENCES,
        weekdays=WEEKDAYS,
        live_ready=live_ready,
        live_reason=live_reason,
        output_language=current_app.config["SETTINGS"].output_language,
    )


@scheduler_bp.post("/schedules")
def create_schedule():
    form = request.form
    interval_raw = form.get("interval_minutes", "").strip()
    try:
        interval_minutes = int(interval_raw) if interval_raw else None
    except ValueError:
        flash("O intervalo precisa ser um número inteiro de minutos.", "error")
        return redirect(url_for("scheduler.schedules"))
    try:
        schedule = _service().create(
            topic=form.get("topic", ""),
            style=form.get("style", "blog"),
            mode=form.get("mode", "parallel"),
            language=(
                form.get("language")
                or current_app.config["SETTINGS"].output_language
                or "pt-BR"
            ),
            include_images=form.get("include_images") == "yes",
            profile=form.get("profile", "normal"),
            cadence=form.get("cadence", "daily"),
            interval_minutes=interval_minutes,
            at_time=form.get("at_time") or None,
            weekday=form.get("weekday") or None,
        )
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("scheduler.schedules"))
    flash(f"Agendamento criado: {schedule.topic}", "info")
    return redirect(url_for("scheduler.schedules"))


@scheduler_bp.post("/schedules/<schedule_id>/toggle")
def toggle_schedule(schedule_id: str):
    schedule = _service().toggle(schedule_id)
    if schedule is None:
        raise NotFound("agendamento não encontrado")
    state = "ativado" if schedule.enabled else "desativado"
    flash(f"Agendamento {state}.", "info")
    return redirect(url_for("scheduler.schedules"))


@scheduler_bp.post("/schedules/<schedule_id>/run")
def run_schedule(schedule_id: str):
    try:
        run_id = _service().run_now(schedule_id)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("scheduler.schedules"))
    if run_id is None:
        raise NotFound("agendamento não encontrado")
    return redirect(url_for("web.run_page", run_id=run_id))


@scheduler_bp.post("/schedules/<schedule_id>/delete")
def delete_schedule(schedule_id: str):
    schedule = _service().store.get(schedule_id)
    if schedule is None:
        raise NotFound("agendamento não encontrado")
    _service().delete(schedule_id)
    flash("Agendamento excluído.", "info")
    return redirect(url_for("scheduler.schedules"))
