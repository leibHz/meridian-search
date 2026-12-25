"""Response cache — SHA-256 canonical keys; PENDING rows are never served (D-09).

Cache key = SHA-256 over canonical JSON (sort_keys, ensure_ascii=False,
compact separators) of EXACTLY the D-09 field set: (model, stage, messages,
tool_choice, reasoning). Canonical serialization makes hits order-insensitive.

Purity semantics (AI-SPEC cache purity — "put after validation/repair"):
- `lookup()` serves ONLY CONFIRMED rows; PENDING rows are skipped, so an
  unvalidated (or repair-failed) payload can never be served.
- The guard chain performs `pending_put` immediately after a SUCCESSFUL
  provider call; `confirm()`/`drop()` belong to the agent layer (BaseAgent,
  plan 04) which knows the validation/repair outcome:
      pending_put(key, stage, raw)  → chain, after successful call
      confirm(key, payload)         → agent, after Pydantic validation passes
      drop(key)                     → agent, after validation/repair failure
- Error and empty payloads never reach the cache at all (the chain skips
  pending_put on them — ROADMAP SC4, D-09).
"""

from __future__ import annotations

import hashlib
import json
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.db import WRITE_LOCK, connect, ensure_tables

_CONFIRMED = "CONFIRMED"
_PENDING = "PENDING"

_TABLES = {"llm": "llm_cache", "search": "search_cache"}


def normalize_request_key(
    model: str,
    stage: str,
    messages: object,
    tool_choice: str | dict | None,
    reasoning: bool,
) -> str:
    """SHA-256 over canonical JSON of exactly the D-09 request field set."""
    canonical = json.dumps(
        {
            "model": model,
            "stage": stage,
            "messages": messages,
            "tool_choice": tool_choice,
            "reasoning": bool(reasoning),
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class CacheService:
    """Cache over the `llm_cache`/`search_cache` tables (keyed by `kind`).

    Owns its persistence directly (no DAO): every op opens a connection via
    app.db helpers; writes are serialized by the module-wide WRITE_LOCK.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        ensure_tables(str(self._db_path))

    @staticmethod
    def table(kind: str) -> str:
        """Map the kind ("llm"/"search") onto its D-09 table name."""
        try:
            return _TABLES[kind]
        except KeyError as error:
            raise ValueError(
                f"cache kind desconhecido {kind!r} — use 'llm' ou 'search'"
            ) from error

    def lookup(self, key: str, kind: str = "llm") -> object | None:
        """Return the CONFIRMED payload for `key`, or None (PENDING skipped)."""
        with closing(connect(self._db_path)) as connection:
            row = connection.execute(
                f"SELECT payload FROM {self.table(kind)} "
                "WHERE cache_key = ? AND state = ?",
                (key, _CONFIRMED),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row[0])

    def pending_put(self, key: str, stage: str, raw: object, *, kind: str = "llm") -> None:
        """Store a PENDING row (invisible to lookup until confirmed)."""
        payload = json.dumps(raw, ensure_ascii=False)
        with WRITE_LOCK, closing(connect(self._db_path)) as connection:
            connection.execute(
                f"INSERT OR REPLACE INTO {self.table(kind)} "
                "(cache_key, stage, state, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                (key, stage, _PENDING, payload, _utc_now_iso()),
            )
            connection.commit()

    def confirm(self, key: str, payload: object, *, kind: str = "llm") -> None:
        """Promote a PENDING row to CONFIRMED with its final payload."""
        encoded = json.dumps(payload, ensure_ascii=False)
        with WRITE_LOCK, closing(connect(self._db_path)) as connection:
            connection.execute(
                f"UPDATE {self.table(kind)} SET state = ?, payload = ? "
                "WHERE cache_key = ?",
                (_CONFIRMED, encoded, key),
            )
            connection.commit()

    def drop(self, key: str, *, kind: str = "llm") -> None:
        """Remove any row for `key` (agent-layer validation/repair failure path)."""
        with WRITE_LOCK, closing(connect(self._db_path)) as connection:
            connection.execute(
                f"DELETE FROM {self.table(kind)} WHERE cache_key = ?", (key,)
            )
            connection.commit()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
