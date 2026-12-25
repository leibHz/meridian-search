"""JobRunner contracts (APP-04): one job at a time, cooperative cancel."""

from __future__ import annotations

from pathlib import Path

import pytest

from app_helpers import make_app
from app.jobs import RunSpec
from app.models.run import Run


@pytest.mark.live
def test_submit_runs_the_pipeline_and_persists_artifacts(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    runner = app.config["JOB_RUNNER"]
    run = runner.submit(
        RunSpec(topic="energia solar no Brasil", style="blog", mode="parallel")
    )
    finished = runner.wait(run.id, timeout=60)
    assert finished is not None
    assert finished.status == "completed"
    run_dir = Path(app.config["DATA_ROOT"]) / "runs" / run.id
    for name in ("trace.json", "sources.json", "plan.json", "article.md", "report.html"):
        assert (run_dir / name).is_file(), name
    events = app.config["EVENT_STORE"].list(run.id)
    states = {event.state for event in events}
    assert {"running", "done"} <= states
    assert any(event.stage == "export" for event in events)


@pytest.mark.live
def test_progress_events_carry_live_counters(tmp_path) -> None:
    app = make_app(tmp_path, live=True)
    runner = app.config["JOB_RUNNER"]
    run = runner.submit(RunSpec(topic="energia solar no Brasil"))
    runner.wait(run.id, timeout=60)
    events = app.config["EVENT_STORE"].list(run.id)
    counters = [event.counters for event in events if event.counters]
    assert counters
    last = counters[-1]
    assert last["queries"] >= 1
    assert last["urls"] >= 1
    assert last["calls"] >= 1


def test_cancel_pending_run_marks_it_cancelled(tmp_path) -> None:
    app = make_app(tmp_path, synchronous=False)
    store = app.config["RUN_STORE"]
    run = Run(id="20260101-000000-abcdef12", topic="pendente", style="blog", mode="parallel")
    store.create(run)
    runner = app.config["JOB_RUNNER"]
    assert runner.cancel(run.id) is True
    assert store.get(run.id).status == "cancelled"
    runner.shutdown()


def test_validate_spec_refuses_bad_input() -> None:
    from app.jobs import validate_spec

    for spec in (
        RunSpec(topic=""),
        RunSpec(topic="x" * 501),
        RunSpec(topic="tema", style="desconhecido"),
        RunSpec(topic="tema", mode="turbo"),
        RunSpec(topic="tema", profile="desconhecido"),
    ):
        try:
            validate_spec(spec)
        except ValueError:
            pass
        else:
            raise AssertionError(f"deveria recusar: {spec}")


def test_run_include_images_choice_reaches_effective_settings(tmp_path) -> None:
    captured = {}

    class _CaptureRunner:
        def __init__(self, *, settings, data_root):
            captured["settings"] = settings
            captured["data_root"] = data_root

        def execute(self, context):
            captured["context"] = context

    def factory(*, settings, data_root):
        return _CaptureRunner(settings=settings, data_root=data_root)

    app = make_app(tmp_path, runner_factory=factory)
    run = app.config["JOB_RUNNER"].submit(
        RunSpec(topic="tema", style="blog", mode="parallel", include_images=False)
    )
    assert run.include_images is False
    assert captured["settings"].include_images is False
    assert captured["context"].settings.include_images is False
