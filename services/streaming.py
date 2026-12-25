"""Live streaming plumbing — per-run stream scope + in-memory live hub.

The provider (`services/live.py`), the agent layer (`app/agents/base.py`) and
the pipeline (`app/pipeline.py`) share a single `StreamScope` through a
`ContextVar`, so the locked `LLMProvider.chat()` signature stays untouched
(test doubles keep working) while real providers can stream deltas.

Two channels:

- persisted events (`EventStore`, SQLite) — progress transitions and completed
  LLM responses (response text + tool calls always; reasoning only when
  `store_reasoning` is enabled);
- live-only deltas (`StreamHub`, in-memory queues) — thinking/text/tool-call
  chunks delivered to the SSE endpoint while the provider produces them.
  Thinking deltas are emitted only when `show_thinking` is enabled and are
  NEVER persisted here (they vanish on reload unless `store_reasoning` also
  saved them with the completed response).
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable


class RunCancelled(Exception):
    """Cooperative cancellation interrupted an in-flight operation."""


def _jsonable(value: object) -> object:
    """Convert provider objects into JSON-serializable structures (best-effort)."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            return _jsonable(dump())
        except Exception:  # noqa: BLE001 — fall through to str()
            pass
    return str(value)


def reasoning_text(details: object) -> str:
    """Extract flat text from provider `reasoning_details` (best-effort)."""
    if not details:
        return ""
    if isinstance(details, str):
        return details
    parts: list[str] = []
    if isinstance(details, Mapping):
        details = [details]
    try:
        iterable = list(details)  # type: ignore[arg-type]
    except TypeError:
        return str(details)
    for item in iterable:
        if isinstance(item, str):
            text = item
        elif isinstance(item, Mapping):
            text = item.get("text") or item.get("summary") or ""
        else:
            text = getattr(item, "text", "") or getattr(item, "summary", "") or ""
        if text:
            parts.append(str(text))
    return "\n".join(parts)


@dataclass
class StreamScope:
    """One run's streaming callbacks + UI/persistence policy."""

    run_id: str = ""
    emit_live: Callable[[dict], None] | None = None
    is_cancelled: Callable[[], bool] | None = None
    persist: Callable[[dict], None] | None = None
    show_thinking: bool = True
    store_reasoning: bool = False
    stage: str = ""
    call_id: int = 0

    def begin_call(self, stage: str) -> int:
        """Tag the next LLM call; returns a run-monotonic call id."""
        self.stage = stage
        self.call_id += 1
        return self.call_id

    def cancelled(self) -> bool:
        if self.is_cancelled is None:
            return False
        try:
            return bool(self.is_cancelled())
        except Exception:  # noqa: BLE001 — cancellation probe never breaks a run
            return False

    def live(self, kind: str, payload: dict) -> None:
        """Publish one ephemeral delta to the SSE subscribers."""
        if kind == "thinking" and not self.show_thinking:
            return
        if self.emit_live is None:
            return
        event = {
            "run_id": self.run_id,
            "call_id": self.call_id,
            "stage": self.stage,
            "type": kind,
        }
        event.update(payload)
        try:
            self.emit_live(event)
        except Exception:  # noqa: BLE001 — live UI must never break the run
            return

    def record_response(self, call_id: int, stage: str, model: str, response) -> None:
        """Persist a completed response (and reasoning only if allowed)."""
        payload = {
            "call_id": int(call_id),
            "stage": str(stage),
            "model": str(model or ""),
            "content": getattr(response, "content", "") or "",
            "tool_calls": _jsonable(list(getattr(response, "tool_calls", None) or [])),
            "usage": _jsonable(dict(getattr(response, "usage", None) or {})),
            "finish_reason": getattr(response, "finish_reason", None) or "stop",
        }
        details = getattr(response, "reasoning_details", None)
        if self.store_reasoning and details:
            payload["reasoning"] = reasoning_text(details)
            payload["reasoning_details"] = _jsonable(details)
        if self.persist is not None:
            try:
                self.persist(payload)
            except Exception:  # noqa: BLE001 — persistence is best-effort here
                return


_CURRENT_SCOPE: ContextVar[StreamScope | None] = ContextVar(
    "meridian_stream_scope", default=None
)


def current_stream() -> StreamScope | None:
    """Active run scope on this thread, or None (tests/CLI-free calls)."""
    return _CURRENT_SCOPE.get()


@contextmanager
def activate_stream(scope: StreamScope):
    token = _CURRENT_SCOPE.set(scope)
    try:
        yield scope
    finally:
        _CURRENT_SCOPE.reset(token)


class StreamHub:
    """In-memory pub/sub per run for live-only deltas (never persisted)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, list[queue.Queue]] = {}

    def subscribe(self, run_id: str) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=2000)
        with self._lock:
            self._subscribers.setdefault(run_id, []).append(q)
        return q

    def unsubscribe(self, run_id: str, q: queue.Queue) -> None:
        with self._lock:
            subscribers = self._subscribers.get(run_id)
            if not subscribers:
                return
            try:
                subscribers.remove(q)
            except ValueError:
                pass
            if not subscribers:
                self._subscribers.pop(run_id, None)

    def publish(self, run_id: str, event: dict) -> None:
        with self._lock:
            subscribers = list(self._subscribers.get(run_id, ()))
        for q in subscribers:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:  # noqa: BLE001 — never block the run thread
                    pass

    def clear(self, run_id: str) -> None:
        """Drop subscribers for a deleted run (SSE loops exit on their own)."""
        with self._lock:
            self._subscribers.pop(run_id, None)
