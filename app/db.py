"""SQLite plumbing — counters and response caches (D-09).

Single-process app on one data file (repo default `data/app.db`; tests always
inject a temp `db_path` constructor-style — RESEARCH P11, no new env vars).
Store policy (Pitfall P2): connection-per-operation with WAL journal mode and
a busy_timeout, every writer serialized by a module-level `threading.Lock`
(so Phase 3/4 readers may run concurrently with the single writer thread).
No DAO/Repository layer: the owning models/services call these helpers
directly (MVC-without-DAO layout decision).

Tables (IF NOT EXISTS bootstrap, D-09):
- `counters(date_key, llm_calls, search_calls)`  — daily budget counters
- `llm_cache(cache_key, stage, state, payload, created_at)`
- `search_cache(...)` — same shape
- `runs(...)` — the run registry the app lists/reopens (Phase 4)
- `events(...)` — the persisted progress stream behind SSE (APP-03)
- `schedules(...)` — recurring topics (APP-08)
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from pathlib import Path

# One writer at a time for the whole process (readers stay lock-free).
WRITE_LOCK = threading.Lock()

_BUSY_TIMEOUT_MS = 5000

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS counters (
    date_key TEXT PRIMARY KEY,
    llm_calls INTEGER NOT NULL,
    search_calls INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key TEXT PRIMARY KEY,
    stage TEXT,
    state TEXT,
    payload TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS search_cache (
    cache_key TEXT PRIMARY KEY,
    stage TEXT,
    state TEXT,
    payload TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    style TEXT NOT NULL,
    mode TEXT NOT NULL,
    language TEXT NOT NULL,
    include_images INTEGER NOT NULL DEFAULT 1,
    profile TEXT NOT NULL DEFAULT 'normal',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    error TEXT,
    partial_reason TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    stage TEXT NOT NULL,
    state TEXT NOT NULL,
    message TEXT,
    counters TEXT,
    kind TEXT NOT NULL DEFAULT 'progress',
    payload TEXT,
    ts REAL NOT NULL,
    UNIQUE(run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, seq);
CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    style TEXT NOT NULL,
    mode TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'pt-BR',
    include_images INTEGER NOT NULL DEFAULT 1,
    profile TEXT NOT NULL DEFAULT 'normal',
    cadence TEXT NOT NULL,
    interval_minutes INTEGER,
    at_time TEXT,
    weekday TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_run_at TEXT
);
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a connection-per-operation (WAL + busy_timeout; caller closes)."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row  # name-based access in the models
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
    return connection


def ensure_tables(db_path: str | Path) -> None:
    """Create the D-09 tables when missing (idempotent bootstrap)."""
    with closing(connect(db_path)) as connection:
        connection.executescript(SCHEMA_SQL)
        # Forward-compatible migration for pre-streaming databases: add the
        # stream event columns when an older `events` table is already there.
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(events)").fetchall()
        }
        if "kind" not in columns:
            connection.execute(
                "ALTER TABLE events ADD COLUMN kind TEXT NOT NULL DEFAULT 'progress'"
            )
        if "payload" not in columns:
            connection.execute("ALTER TABLE events ADD COLUMN payload TEXT")
        connection.commit()


def get_counters(db_path: str | Path, date_key: str) -> tuple[int, int]:
    """Return (llm_calls, search_calls) recorded for `date_key` (0,0 when absent)."""
    with closing(connect(db_path)) as connection:
        row = connection.execute(
            "SELECT llm_calls, search_calls FROM counters WHERE date_key = ?",
            (date_key,),
        ).fetchone()
    if row is None:
        return 0, 0
    return int(row[0]), int(row[1])


def increment_counters(
    db_path: str | Path,
    date_key: str,
    llm_delta: int = 0,
    search_delta: int = 0,
) -> None:
    """Atomically bump the daily counters (upsert; serialized by WRITE_LOCK)."""
    with WRITE_LOCK, closing(connect(db_path)) as connection:
        connection.execute(
            """
            INSERT INTO counters (date_key, llm_calls, search_calls)
            VALUES (?, ?, ?)
            ON CONFLICT(date_key) DO UPDATE SET
                llm_calls = llm_calls + excluded.llm_calls,
                search_calls = search_calls + excluded.search_calls
            """,
            (date_key, llm_delta, search_delta),
        )
        connection.commit()
