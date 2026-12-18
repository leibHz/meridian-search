"""Run model + RunStore — the application's run registry (APP-01/APP-06).

Models own persistence (MVC-without-DAO): `Run` is the record shape and
`RunStore` owns the `runs` table in `data/app.db`. One row per research run;
the artifact folder stays `data/runs/<id>/` (Phase 2's contract, unchanged).

Statuses: pending → running → completed | failed | cancelled. A run that
degrades to the best partial result is still `completed` — the partial reason
is carried on `partial_reason` and rendered by the report (D-08).
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app.db import WRITE_LOCK, connect, ensure_tables


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Run:
    """One research run's registry row."""

    id: str
    topic: str
    style: str
    mode: str
    language: str = "pt-BR"
    include_images: bool = True
    profile: str = "normal"
    status: str = "pending"
    created_at: str = field(default_factory=utc_now_iso)
    finished_at: str | None = None
    error: str | None = None
    partial_reason: str | None = None
    duration_ms: int = 0  # derived from trace.json for history (not persisted)

    def to_dict(self) -> dict:
        return asdict(self)


class RunStore:
    """CRUD over the `runs` table (models own their persistence)."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        ensure_tables(self._db_path)

    def create(self, run: Run) -> None:
        with WRITE_LOCK, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO runs (
                    id, topic, style, mode, language, include_images, profile,
                    status, created_at, finished_at, error, partial_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id, run.topic, run.style, run.mode, run.language,
                    int(run.include_images), run.profile, run.status,
                    run.created_at, run.finished_at, run.error,
                    run.partial_reason,
                ),
            )
            connection.commit()

    def get(self, run_id: str) -> Run | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
        return self._from_row(row) if row is not None else None

    def list(
        self,
        *,
        search: str = "",
        limit: int = 50,
    ) -> list[Run]:
        clauses: list[str] = []
        params: list[object] = []
        if search:
            clauses.append("topic LIKE ?")
            params.append(f"%{search}%")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(int(limit))
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM runs {where} ORDER BY created_at DESC, id DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def mark_unfinished_failed(self, reason: str) -> list[str]:
        """Close runs left pending/running by an unclean app shutdown.

        The in-memory queue does not survive a process restart, so these rows
        can never progress. Returns the affected ids so the composition root
        can append the matching terminal event.
        """
        with WRITE_LOCK, self._connect() as connection:
            rows = connection.execute(
                "SELECT id FROM runs WHERE status IN ('pending', 'running')"
            ).fetchall()
            ids = [str(row["id"]) for row in rows]
            if ids:
                connection.execute(
                    """
                    UPDATE runs
                    SET status = 'failed', finished_at = ?, error = ?
                    WHERE status IN ('pending', 'running')
                    """,
                    (utc_now_iso(), reason),
                )
                connection.commit()
        return ids

    def update(self, run_id: str, **fields) -> None:
        allowed = {
            "status", "finished_at", "error", "partial_reason",
            "include_images", "profile", "topic", "style", "mode", "language",
        }
        if not fields or set(fields) - allowed:
            raise ValueError(f"campos de run inválidos: {set(fields) - allowed}")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values())
        values.append(run_id)
        with WRITE_LOCK, self._connect() as connection:
            connection.execute(
                f"UPDATE runs SET {assignments} WHERE id = ?", values
            )
            connection.commit()

    def delete(self, run_id: str) -> None:
        with WRITE_LOCK, self._connect() as connection:
            connection.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            connection.execute("DELETE FROM events WHERE run_id = ?", (run_id,))
            connection.commit()

    def count(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) FROM runs").fetchone()
        return int(row[0]) if row else 0

    # ---------- internals ----------

    def _connect(self) -> sqlite3.Connection:
        return connect(self._db_path)

    @staticmethod
    def _from_row(row: sqlite3.Row) -> Run:
        return Run(
            id=row["id"],
            topic=row["topic"],
            style=row["style"],
            mode=row["mode"],
            language=row["language"],
            include_images=bool(row["include_images"]),
            profile=row["profile"],
            status=row["status"],
            created_at=row["created_at"],
            finished_at=row["finished_at"],
            error=row["error"],
            partial_reason=row["partial_reason"],
        )
