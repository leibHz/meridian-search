"""Trace/trace.json matrix — locks the D-11/D-15 observability contract.

Proven behaviors of core/trace.py:
- run ids are sortable: lexicographic order equals time order for
  same-day ids (fixed-width UTC stamp + 8-hex uuid tail, hyphen-joined);
- two ids generated in the same instant differ by the uuid suffix;
- ensure_run_folder is idempotent and confined to data_root/runs/<id>
  (misshapen ids are refused — the id is generated, never user-supplied);
- trace.json is append-all JSONL: reopening EXTENDS, never truncates;
- one line per event with EXACTLY the D-11 fields (ts, stage, model,
  calls, est_tokens, duration_ms) — `warning` present only when given;
- the stage argument is validated against the locked D-15 vocabulary;
- the writer works as a context manager (close on exit).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.trace import STAGES, TraceWriter, ensure_run_folder, generate_run_id

_EARLY = datetime(2026, 10, 23, 12, 0, 0, tzinfo=timezone.utc)
_LATER = _EARLY + timedelta(seconds=1)
_SAME_INSTANT = _EARLY.replace(microsecond=500_000)


def test_run_id_lexicographic_order_equals_time_order() -> None:
    first = generate_run_id(now=_EARLY)
    second = generate_run_id(now=_LATER)
    assert first < second  # same day: lexicographic sort == creation order
    parts = first.split("-")
    assert [len(part) for part in parts] == [8, 6, 8]  # stamp + uuid shape
    int(parts[2], 16)  # the 8-char suffix is hex


def test_same_instant_ids_differ_by_uuid_suffix() -> None:
    one = generate_run_id(now=_SAME_INSTANT)
    two = generate_run_id(now=_SAME_INSTANT)
    assert one != two  # the uuid suffix disambiguates collisions
    assert one.split("-")[:2] == two.split("-")[:2]  # same timestamp prefix


def test_ensure_run_folder_idempotent_and_confined(tmp_path: Path) -> None:
    run_id = generate_run_id(now=_EARLY)
    folder = ensure_run_folder(tmp_path, run_id)
    assert folder == tmp_path / "runs" / run_id
    assert folder.is_dir()
    assert ensure_run_folder(tmp_path, run_id) == folder  # idempotent
    with pytest.raises(ValueError):
        ensure_run_folder(tmp_path, "../escape")  # never user-supplied ids


def _event_keys(line: str) -> set[str]:
    return set(json.loads(line))


def test_emit_event_field_set_exact_without_warning(tmp_path: Path) -> None:
    path = tmp_path / "runs" / "x" / "trace.json"
    with TraceWriter(path) as writer:
        writer.emit("scope", model="", calls=1, est_tokens=37, duration_ms=4)
    line = path.read_text(encoding="utf-8").splitlines()[0]
    assert _event_keys(line) == {
        "ts", "stage", "model", "calls", "est_tokens", "duration_ms",
    }  # `warning` key EXISTS only when there is one (D-11)
    event = json.loads(line)
    assert event["stage"] == "scope"
    assert isinstance(event["ts"], float)
    assert event["calls"] == 1 and event["est_tokens"] == 37 and event["duration_ms"] == 4


def test_emit_includes_warning_key_only_when_present(tmp_path: Path) -> None:
    path = tmp_path / "trace.json"
    with TraceWriter(path) as writer:
        writer.emit("plan", "", 0, 0, 0, warning="stage pending implementation")
    event = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert event["warning"] == "stage pending implementation"
    assert set(event) - {"warning"} == {
        "ts", "stage", "model", "calls", "est_tokens", "duration_ms",
    }


def test_reopening_extends_never_truncates(tmp_path: Path) -> None:
    path = tmp_path / "trace.json"
    with TraceWriter(path) as writer:
        writer.emit("scope", "", 1, 10, 1)
    with TraceWriter(path) as writer:  # SECOND opening over the same file
        writer.emit("interview", "", 0, 0, 0, warning="x")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2  # append-all: first line intact, second added
    assert json.loads(lines[0])["stage"] == "scope"
    assert json.loads(lines[1])["stage"] == "interview"


def test_unknown_stage_rejected(tmp_path: Path) -> None:
    with TraceWriter(tmp_path / "trace.json") as writer:
        with pytest.raises(ValueError, match="vocabulário D-15"):
            writer.emit("nonsense", "", 0, 0, 0)
        with pytest.raises(ValueError):
            writer.emit("SCOPE", "", 0, 0, 0)  # lowercase-only vocabulary


def test_stage_vocabulary_tuple_locked() -> None:
    assert STAGES == (
        "scope", "interview", "plan", "round", "review",
        "write", "polish", "verify", "export",
    )
