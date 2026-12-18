"""Event model + EventStore — the persisted progress stream (APP-03).

Every stage transition is one immutable row in `events`, so an SSE client can
replay the run after a page reload (events survive the request that produced
them) and the execution page can fall back to polling. `seq` is per-run,
monotonic and gap-free under the single writer lock — the SSE cursor the
browser sends back as `?after=<seq>`.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from app.db import WRITE_LOCK, connect, ensure_tables

EVENT_STATES = ("pending", "running", "done", "completed", "failed", "cancelled")


@dataclass
class RunEvent:
    run_id: str
    seq: int
    stage: str
    state: str
    message: str | None = None
    counters: dict | None = None
    ts: float = 0.0
    kind: str = "progress"
    payload: dict | None = None

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "seq": self.seq,
            "stage": self.stage,
            "state": self.state,
            "message": self.message,
            "counters": self.counters or {},
            "kind": self.kind,
            "payload": self.payload or {},
            "ts": self.ts,
        }


class EventStore:
    """Append-only event log over the `events` table."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        ensure_tables(self._db_path)

    def append(
        self,
        run_id: str,
        stage: str,
        state: str,
        *,
        message: str | None = None,
        counters: dict | None = None,
        kind: str = "progress",
        payload: dict | None = None,
    ) -> RunEvent:
        if state not in EVENT_STATES:
            raise ValueError(f"estado de evento inválido: {state!r}")
        with WRITE_LOCK, self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM events WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            seq = int(row[0]) + 1 if row else 1
            ts = time.time()
            connection.execute(
                """
                INSERT INTO events
                (run_id, seq, stage, state, message, counters, kind, payload, ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, seq, stage, state, message,
                    json.dumps(counters or {}, ensure_ascii=False, default=str),
                    kind,
                    json.dumps(payload or {}, ensure_ascii=False, default=str),
                    ts,
                ),
            )
            connection.commit()
        return RunEvent(
            run_id=run_id, seq=seq, stage=stage, state=state,
            message=message, counters=counters or {}, ts=ts,
            kind=kind, payload=payload or {},
        )

    def list(self, run_id: str, *, after: int = 0) -> list[RunEvent]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM events WHERE run_id = ? AND seq > ? ORDER BY seq ASC",
                (run_id, int(after)),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def delete(self, run_id: str) -> None:
        with WRITE_LOCK, self._connect() as connection:
            connection.execute("DELETE FROM events WHERE run_id = ?", (run_id,))
            connection.commit()

    def _connect(self) -> sqlite3.Connection:
        return connect(self._db_path)

    @staticmethod
    def _from_row(row: sqlite3.Row) -> RunEvent:
        try:
            counters = json.loads(row["counters"] or "{}")
        except json.JSONDecodeError:
            counters = {}
        keys = row.keys()
        kind = row["kind"] if "kind" in keys and row["kind"] else "progress"
        try:
            payload = json.loads(row["payload"] or "{}") if "payload" in keys else {}
        except json.JSONDecodeError:
            payload = {}
        return RunEvent(
            run_id=row["run_id"],
            seq=int(row["seq"]),
            stage=row["stage"],
            state=row["state"],
            message=row["message"],
            counters=counters,
            ts=float(row["ts"]),
            kind=kind,
            payload=payload if isinstance(payload, dict) else {},
        )
