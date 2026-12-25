"""Streaming integration: events migration, jobs, UI, SSE and settings."""

from __future__ import annotations

import json
import sqlite3
import threading
import time

from app.jobs import RunSpec
from app.models.event import EventStore
from app.models.run import Run
from app_helpers import csrf_from, make_app


def test_event_store_migrates_legacy_events_table(tmp_path) -> None:
    db_path = tmp_path / "old.db"
    connection = sqlite3.connect(db_path)
    connection.executescript(
        """
        CREATE TABLE events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            stage TEXT NOT NULL,
            state TEXT NOT NULL,
            message TEXT,
            counters TEXT,
            ts REAL NOT NULL,
            UNIQUE(run_id, seq)
        );
        INSERT INTO events (run_id, seq, stage, state, message, counters, ts)
        VALUES ('run1', 1, 'scope', 'done', NULL, '{}', 1.0);
        """
    )
    connection.commit()
    connection.close()

    store = EventStore(db_path)
    legacy = store.list("run1")
    assert len(legacy) == 1
    assert legacy[0].kind == "progress"
    assert legacy[0].payload == {}

    store.append(
        "run1",
        "scope",
        "done",
        kind="llm_response",
        payload={"content": "x", "tool_calls": []},
    )
    listed = store.list("run1")
    assert listed[-1].to_dict()["kind"] == "llm_response"
    assert listed[-1].to_dict()["payload"]["content"] == "x"


def test_job_runner_wires_stream_hub_and_event_store(tmp_path) -> None:
    gate = threading.Event()

    class _Runner:
        def execute(self, context):
            assert gate.wait(5)
            context.stream_emit(
                {
                    "call_id": 1,
                    "stage": "scope",
                    "type": "text",
                    "delta": "oi",
                }
            )
            context.record_event(
                "llm_response",
                "scope",
                "done",
                {"content": "resposta", "reasoning": "oculto"},
            )
            context.counters_emit(
                "scope", {"rounds": 0, "queries": 0, "urls": 0, "calls": 1}
            )

    def _factory(settings, data_root):
        return _Runner()

    app = make_app(tmp_path, synchronous=False, runner_factory=_factory)
    runner = app.config["JOB_RUNNER"]
    run = runner.submit(RunSpec(topic="tema"))
    queue = app.config["STREAM_HUB"].subscribe(run.id)
    gate.set()
    try:
        finished = runner.wait(run.id, timeout=5)
        assert finished is not None and finished.status == "completed"
        live_event = queue.get(timeout=2)
    finally:
        app.config["STREAM_HUB"].unsubscribe(run.id, queue)
        runner.shutdown()

    assert live_event["run_id"] == run.id
    assert live_event["type"] == "text"
    assert live_event["delta"] == "oi"
    persisted = [
        event
        for event in app.config["EVENT_STORE"].list(run.id)
        if event.kind == "llm_response"
    ]
    assert len(persisted) == 1
    assert persisted[0].payload["content"] == "resposta"
    assert persisted[0].payload["reasoning"] == "oculto"
    counter_events = [
        event
        for event in app.config["EVENT_STORE"].list(run.id)
        if event.kind == "counters"
    ]
    assert len(counter_events) == 1
    assert counter_events[0].stage == "scope"
    assert counter_events[0].counters["calls"] == 1


def test_cancel_route_stops_running_job(tmp_path) -> None:
    started = threading.Event()

    class _Runner:
        def execute(self, context):
            started.set()
            deadline = time.time() + 5
            while not context.cancelled and time.time() < deadline:
                time.sleep(0.01)

    def _factory(settings, data_root):
        return _Runner()

    app = make_app(tmp_path, synchronous=False, runner_factory=_factory)
    runner = app.config["JOB_RUNNER"]
    run = runner.submit(RunSpec(topic="tema"))
    try:
        assert started.wait(5)
        client = app.test_client()
        token = csrf_from(client)
        response = client.post(
            f"/runs/{run.id}/cancel", data={"csrf_token": token}
        )
        assert response.status_code == 302
        finished = runner.wait(run.id, timeout=5)
        assert finished is not None and finished.status == "cancelled"
    finally:
        runner.shutdown()

    events = app.config["EVENT_STORE"].list(run.id)
    assert any(
        event.stage == "run" and event.state == "cancelled" for event in events
    )


def test_run_page_transcript_thinking_gating_and_sse(tmp_path) -> None:
    app = make_app(tmp_path)
    run_id = "20260101-000000-abcdef12"
    app.config["RUN_STORE"].create(
        Run(
            id=run_id,
            topic="tema",
            style="blog",
            mode="parallel",
            status="running",
        )
    )
    events = app.config["EVENT_STORE"]
    events.append(run_id, "run", "running", message="run started")
    events.append(run_id, "scope", "running")
    payload = {
        "call_id": 1,
        "stage": "scope",
        "model": "vendor/model",
        "content": "Resposta salva",
        "reasoning": "pensamento salvo",
        "tool_calls": [
            {"id": "call_1", "name": "emit", "arguments": "{}"}
        ],
    }
    events.append(run_id, "scope", "done", kind="llm_response", payload=payload)
    events.append(run_id, "scope", "done")

    client = app.test_client()
    response = client.get(f"/runs/{run_id}")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Cancel" in body
    assert f"/runs/{run_id}/cancel" in body
    assert "Resposta salva" in body
    assert "pensamento salvo" in body
    assert "emit" in body
    assert 'data-show-thinking="true"' in body

    app.config["SETTINGS"] = app.config["SETTINGS"].model_copy(
        update={"show_thinking": False}
    )
    saved_only = client.get(f"/runs/{run_id}").get_data(as_text=True)
    # Saved reasoning belongs to the run history even when live thinking is off.
    assert "pensamento salvo" in saved_only
    assert "Resposta salva" in saved_only
    assert 'data-show-thinking="false"' in saved_only

    api = client.get(f"/api/v1/runs/{run_id}/events?after=0")
    assert api.status_code == 200
    api_events = api.get_json()["events"]
    llm_events = [e for e in api_events if e.get("kind") == "llm_response"]
    assert len(llm_events) == 1
    assert llm_events[0]["payload"]["content"] == "Resposta salva"

    app.config["RUN_STORE"].update(
        run_id, status="completed", finished_at="2026-01-01T00:00:00"
    )
    sse = client.get(f"/runs/{run_id}/events?after=0")
    assert sse.status_code == 200
    assert sse.headers["Content-Type"].startswith("text/event-stream")
    stream_body = sse.get_data(as_text=True)
    assert "event: progress" in stream_body
    assert '"kind": "llm_response"' in stream_body
    assert "event: done" in stream_body


def test_startup_marks_orphaned_runs_failed(tmp_path) -> None:
    app = make_app(tmp_path)
    store = app.config["RUN_STORE"]
    events = app.config["EVENT_STORE"]
    running_id = "20260101-000000-abcdef12"
    pending_id = "20260101-000000-abcdef13"
    done_id = "20260101-000000-abcdef14"
    store.create(
        Run(
            id=running_id,
            topic="em execuÃ§Ã£o",
            style="blog",
            mode="parallel",
            status="running",
        )
    )
    store.create(
        Run(
            id=pending_id,
            topic="na fila",
            style="blog",
            mode="parallel",
            status="pending",
        )
    )
    store.create(
        Run(
            id=done_id,
            topic="concluÃ­do",
            style="blog",
            mode="parallel",
            status="completed",
            finished_at="2026-01-01T00:00:00",
        )
    )
    events.append(running_id, "run", "running", message="run started")

    restarted = make_app(tmp_path)
    for run_id in (running_id, pending_id):
        run = restarted.config["RUN_STORE"].get(run_id)
        assert run is not None
        assert run.status == "failed"
        assert "interrupted" in (run.error or "").lower()
        terminal = [
            event
            for event in restarted.config["EVENT_STORE"].list(run_id)
            if event.stage == "run" and event.state == "failed"
        ]
        assert terminal

    finished = restarted.config["RUN_STORE"].get(done_id)
    assert finished is not None and finished.status == "completed"


def test_settings_expose_streaming_options_not_language(tmp_path) -> None:
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf_from(client)
    body = client.get("/settings").get_data(as_text=True)
    assert 'name="output.show_thinking"' in body
    assert 'name="output.store_reasoning"' in body
    assert 'name="output.language"' not in body

    response = client.post(
        "/settings",
        data={
            "csrf_token": token,
            "output.__present": "1",
            "output.show_thinking": "1",
            "output.store_reasoning": "1",
            "output.use_tool_calling": "1",
            "output.include_images": "1",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert app.config["SETTINGS"].show_thinking is True
    assert app.config["SETTINGS"].store_reasoning is True
    saved = json.loads((tmp_path / "meridian.json").read_text(encoding="utf-8"))
    assert saved["output"]["show_thinking"] is True
    assert saved["output"]["store_reasoning"] is True


def _create_run(app, run_id: str, status: str = "running") -> None:
    app.config["RUN_STORE"].create(
        Run(
            id=run_id,
            topic="tema",
            style="blog",
            mode="parallel",
            status=status,
        )
    )


def test_job_failure_cleans_state_and_emits_one_terminal_event(tmp_path) -> None:
    def _boom(settings, data_root):
        raise RuntimeError("boom")

    app = make_app(tmp_path, runner_factory=_boom)
    runner = app.config["JOB_RUNNER"]
    run = runner.submit(RunSpec(topic="tema"))
    finished = app.config["RUN_STORE"].get(run.id)
    assert finished is not None
    assert finished.status == "failed"
    assert finished.error == "boom"
    terminal = [
        event
        for event in app.config["EVENT_STORE"].list(run.id)
        if event.stage == "run" and event.state == "failed"
    ]
    assert len(terminal) == 1
    assert runner._cancel_events == {}
    assert runner._contexts == {}


def test_job_webhook_uses_settings_snapshot_from_submit(tmp_path, monkeypatch) -> None:
    from app.config import Settings

    gate = threading.Event()
    delivered: list[tuple[str, dict]] = []

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b""

    def _fake_urlopen(request, timeout=0):
        delivered.append((request.full_url, json.loads(request.data.decode("utf-8"))))
        return _Response()

    monkeypatch.setattr("app.jobs.urllib.request.urlopen", _fake_urlopen)

    class _Runner:
        def execute(self, context):
            assert gate.wait(5)

    settings = Settings(_env_file=None, webhook_url="http://hook-a.test/run")
    app = make_app(
        tmp_path,
        settings=settings,
        synchronous=False,
        runner_factory=lambda settings, data_root: _Runner(),
    )
    runner = app.config["JOB_RUNNER"]
    run = runner.submit(RunSpec(topic="tema"))
    runner.settings = settings.model_copy(
        update={"webhook_url": "http://hook-b.test/run"}
    )
    gate.set()
    try:
        finished = runner.wait(run.id, timeout=5)
        assert finished is not None and finished.status == "completed"
        deadline = time.time() + 5
        while not delivered and time.time() < deadline:
            time.sleep(0.01)
    finally:
        runner.shutdown()
    assert delivered
    assert delivered[0][0] == "http://hook-a.test/run"
    assert delivered[0][1]["run_id"] == run.id


def test_pending_run_cancelled_before_start_fires_webhook_and_cleans_up(
    tmp_path, monkeypatch
) -> None:
    gate = threading.Event()
    delivered: list[tuple[str, dict]] = []

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b""

    def _fake_urlopen(request, timeout=0):
        delivered.append((request.full_url, json.loads(request.data.decode("utf-8"))))
        return _Response()

    monkeypatch.setattr("app.jobs.urllib.request.urlopen", _fake_urlopen)

    class _Runner:
        def execute(self, context):
            if context.topic == "first":
                assert gate.wait(5)

    from app.config import Settings

    settings = Settings(_env_file=None, webhook_url="http://hook.test/run")
    app = make_app(
        tmp_path,
        settings=settings,
        synchronous=False,
        runner_factory=lambda settings, data_root: _Runner(),
    )
    runner = app.config["JOB_RUNNER"]
    first = runner.submit(RunSpec(topic="first"))
    second = runner.submit(RunSpec(topic="second"))
    try:
        runner.cancel(second.id)
        gate.set()
        done_first = runner.wait(first.id, timeout=5)
        assert done_first is not None and done_first.status == "completed"
        deadline = time.time() + 5
        while not delivered and time.time() < deadline:
            time.sleep(0.01)
        assert runner._cancel_events == {}
    finally:
        runner.shutdown()
    second_events = delivered and [entry for entry in delivered if entry[1]["run_id"] == second.id]
    assert second_events
    assert second_events[0][1]["status"] == "cancelled"


def test_delete_run_cancels_running_and_clears_stream_hub(tmp_path) -> None:
    started = threading.Event()

    class _Runner:
        def execute(self, context):
            started.set()
            deadline = time.time() + 5
            while not context.cancelled and time.time() < deadline:
                time.sleep(0.01)

    app = make_app(
        tmp_path,
        synchronous=False,
        runner_factory=lambda settings, data_root: _Runner(),
    )
    runner = app.config["JOB_RUNNER"]
    hub = app.config["STREAM_HUB"]
    run = runner.submit(RunSpec(topic="tema"))
    hub.subscribe(run.id)
    try:
        assert started.wait(5)
        client = app.test_client()
        response = client.post(
            f"/runs/{run.id}/delete", data={"csrf_token": csrf_from(client)}
        )
        assert response.status_code == 302
        assert app.config["RUN_STORE"].get(run.id) is None
        assert hub._subscribers.get(run.id) is None
        deadline = time.time() + 5
        while time.time() < deadline and runner._cancel_events:
            time.sleep(0.01)
        assert runner._cancel_events == {}
    finally:
        runner.shutdown()


def test_run_events_reject_invalid_after_cursor(tmp_path) -> None:
    app = make_app(tmp_path)
    run_id = "20260101-000000-abcdef12"
    _create_run(app, run_id, status="completed")
    client = app.test_client()
    assert client.get(f"/runs/{run_id}/events?after=abc").status_code == 400
    assert client.get(f"/runs/{run_id}/events?after=-1").status_code == 400
    assert client.get(f"/api/v1/runs/{run_id}/events?after=abc").status_code == 400
    assert client.get(f"/api/v1/runs/{run_id}/events?after=-1").status_code == 400


def test_run_page_script_guards_status_polling_and_persisted_live_race(tmp_path) -> None:
    app = make_app(tmp_path)
    run_id = "20260101-000000-abcdef12"
    _create_run(app, run_id, status="running")
    client = app.test_client()
    body = client.get(f"/runs/{run_id}").get_data(as_text=True)
    assert 'if (event.stage === "run")' in body
    assert "entry.finalized = true" in body
    assert "if (entry.finalized) { return; }" in body
    assert "clearInterval(pollTimer)" in body
    assert "if (!response.ok)" in body
    assert 'event.kind === "counters"' in body
    assert "function applyCounters(counters)" in body


def test_run_page_renders_latest_counter_event_and_scripts_handle_counters(
    tmp_path,
) -> None:
    app = make_app(tmp_path)
    run_id = "20260101-000000-abcdef12"
    _create_run(app, run_id, status="running")
    events = app.config["EVENT_STORE"]
    events.append(run_id, "run", "running", message="run started", counters={"calls": 0})
    events.append(run_id, "scope", "running", counters={"calls": 0})
    events.append(
        run_id, "scope", "running", kind="counters", counters={"calls": 1}
    )
    events.append(
        run_id, "round", "running", kind="counters", counters={"calls": 3}
    )
    body = app.test_client().get(f"/runs/{run_id}").get_data(as_text=True)
    assert 'id="c-calls">3<' in body
    assert 'event.kind === "counters"' in body
    assert "function applyCounters(counters)" in body

