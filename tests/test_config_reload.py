"""Per-run configuration reload (spec §6): edits apply without a restart."""

from __future__ import annotations

import pytest

from app.jobs import RunSpec
from app_helpers import make_app
from services.configfile import save_raw


class _StubRunner:
    def execute(self, context):
        return None


def _factory(captured):
    def build(settings, data_root):
        captured["settings"] = settings
        return _StubRunner()

    return build


def test_run_start_reloads_meridian_json(tmp_path):
    captured = {}
    app = make_app(tmp_path, runner_factory=_factory(captured))
    save_raw(tmp_path, {"llm": {"models": {"research": "v/new", "writing": "v/new"}}})
    runner = app.config["JOB_RUNNER"]
    run = runner.submit(RunSpec(topic="tema"))
    assert runner.wait(run.id, timeout=5) is not None
    assert captured["settings"].model_for("plan") == "v/new"


def test_invalid_file_at_run_start_refuses(tmp_path):
    app = make_app(tmp_path, runner_factory=_factory({}))
    (tmp_path / "meridian.json").write_text("{bad", encoding="utf-8")
    runner = app.config["JOB_RUNNER"]
    with pytest.raises(ValueError) as excinfo:
        runner.submit(RunSpec(topic="tema"))
    assert "inválido" in str(excinfo.value)
    assert runner.store.count() == 0
