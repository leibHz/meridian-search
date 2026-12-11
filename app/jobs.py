"""JobRunner — background execution + cooperative cancellation (APP-04).

One ThreadPoolExecutor with ONE worker (the single-process invariant the
owner's local-run contract mandates): at most one research run executes at a
time, and every submitted job is queued in order. Cancellation is cooperative:
`cancel()` flips the RunContext flag between agent steps, exactly the hook the
Phase-2 runner already checks at every stage boundary.

Progress: the runner's `ctx.progress` callback mirrors every stage transition
into the persisted `events` table (APP-03) — the same rows the SSE endpoint
replays and the polling fallback reads. Progress reporting never breaks a run.

The runner itself stays the Phase-2 composition root (`PipelineRunner.execute`)
— this class owns job lifecycle, persistence and the cancel flag, never
research logic.
"""

from __future__ import annotations

import json
import threading
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from app.config import Settings
from app.models.event import EventStore
from app.models.run import Run, RunStore, utc_now_iso
from app.pipeline import PipelineRunner, RunContext
from core.rules import evaluate_live
from core.trace import ensure_run_folder, generate_run_id
from services.presets import KNOWN_STYLES
from services.profiles import DEFAULT_PROFILE, PROFILES, apply_profile, load_profile

TERMINAL_STATUSES = ("completed", "failed", "cancelled")


@dataclass(frozen=True)
class RunSpec:
    """One validated run request (form or API)."""

    topic: str
    style: str = "blog"
    mode: str = "parallel"
    language: str = "pt-BR"
    include_images: bool = True
    profile: str = DEFAULT_PROFILE


def resolve_language(value: str | None, settings: Settings) -> str:
    """Per-run language: explicit choice, else OUTPUT_LANGUAGE, else pt-BR."""
    language = (value or getattr(settings, "output_language", "") or "pt-BR").strip()
    if not language or len(language) > 32:
        raise ValueError("Idioma inválido.")
    return language


def validate_spec(spec: RunSpec) -> None:
    """Fail-closed request validation with direct pt-BR messages (DSGN-07)."""
    topic = (spec.topic or "").strip()
    if not topic:
        raise ValueError("Informe um tema para a pesquisa.")
    if len(topic) > 500:
        raise ValueError("O tema precisa ter no máximo 500 caracteres.")
    if spec.style not in KNOWN_STYLES:
        raise ValueError("Estilo de relatório desconhecido.")
    if spec.mode not in ("parallel", "eco"):
        raise ValueError("Modo de execução desconhecido.")
    if spec.profile not in PROFILES:
        raise ValueError("Perfil de execução desconhecido.")
    if len(spec.language) > 32:
        raise ValueError("Idioma inválido.")


class JobRunner:
    """Queue + execute runs, one at a time, with cooperative cancellation."""

    def __init__(
        self,
        *,
        settings: Settings,
        data_root: Path,
        db_path: Path,
        runner_factory: Callable[..., PipelineRunner] | None = None,
        max_workers: int = 1,
        synchronous: bool = False,
        config_root: Path | None = None,
    ) -> None:
        self.settings = settings
        self.config_error: str | None = None
        self.config_root = Path(config_root) if config_root is not None else None
        self.data_root = Path(data_root)
        self.db_path = Path(db_path)
        # None = the real PipelineRunner (live providers). Tests pass a
        # factory that builds a runner with scripted providers instead.
        self._runner_factory = runner_factory
        self.store = RunStore(db_path)
        self.events = EventStore(db_path)
        self._synchronous = synchronous
        self._executor = None if synchronous else ThreadPoolExecutor(max_workers=max_workers)
        self._contexts: dict[str, RunContext] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    # ---------- public API ----------

    @property
    def uses_live_providers(self) -> bool:
        """True when runs build the real LLM/search providers (no injection)."""
        return self._runner_factory is None

    def live_state(self) -> tuple[bool, str]:
        """(ready, reason): is the live configuration complete?

        With an injected runner factory (tests) no live provider is ever
        built, so there is nothing to check.
        """
        if self.config_error:
            return False, f"meridian.json inválido: {self.config_error}"
        if not self.uses_live_providers:
            return True, "ok"
        decision = evaluate_live(self.settings)
        return decision.allowed, decision.reason

    def _refresh_settings(self) -> None:
        """Reload configuration at run start when meridian.json exists.

        An invalid file refuses the run with the parse/schema reason; without
        a file the settings injected at construction stay in force.
        """
        if self.config_root is None:
            return
        from services.configfile import config_path, load_raw

        if not config_path(self.config_root).is_file():
            return
        _data, error = load_raw(self.config_root)
        if error:
            raise ValueError(f"meridian.json inválido: {error}")
        from app.config import load_settings

        self.settings = load_settings(self.config_root)

    def submit(self, spec: RunSpec) -> Run:
        """Validate, persist a pending run and queue it.

        Raises ValueError (pt-BR reason) when the live configuration is
        incomplete — nothing is persisted or queued in that case.
        """
        validate_spec(spec)
        self._refresh_settings()
        ready, reason = self.live_state()
        if not ready:
            raise ValueError(reason)
        profile = load_profile(spec.profile)
        run_id = generate_run_id()
        run = Run(
            id=run_id,
            topic=spec.topic.strip(),
            style=spec.style,
            mode=profile.mode if spec.profile != "normal" else spec.mode,
            language=spec.language,
            include_images=spec.include_images,
            profile=spec.profile,
            status="pending",
        )
        self.store.create(run)
        self.events.append(run.id, "run", "pending", message="execução na fila")
        cancel_event = threading.Event()
        with self._lock:
            self._cancel_events[run.id] = cancel_event
        if self._synchronous:
            self._execute(run.id, spec, cancel_event)
        else:
            self._executor.submit(self._execute, run.id, spec, cancel_event)  # type: ignore[union-attr]
        return run

    def cancel(self, run_id: str) -> bool:
        """Request cooperative cancellation; True when the run exists."""
        run = self.store.get(run_id)
        if run is None:
            return False
        with self._lock:
            cancel_event = self._cancel_events.get(run_id)
            context = self._contexts.get(run_id)
        if cancel_event is not None:
            cancel_event.set()
        if context is not None:
            context.cancelled = True
        if run.status in ("pending", "running"):
            self.events.append(run_id, "run", "cancelled", message="cancelamento solicitado")
            if run.status == "pending":
                self.store.update(
                    run_id, status="cancelled", finished_at=utc_now_iso()
                )
        return True

    def wait(self, run_id: str, timeout: float = 60.0) -> Run | None:
        """Block until the run reaches a terminal status (tests / demo)."""
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            run = self.store.get(run_id)
            if run is not None and run.status in TERMINAL_STATUSES:
                return run
            time.sleep(0.05)
        return self.store.get(run_id)

    def shutdown(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False)

    # ---------- execution ----------

    def _progress(self, run_id: str):
        def callback(stage: str, state: str, message, counters) -> None:
            self.events.append(
                run_id, stage, state, message=message, counters=counters
            )

        return callback

    def _execute(self, run_id: str, spec: RunSpec, cancel_event: threading.Event) -> None:
        run = self.store.get(run_id)
        if run is None:
            return
        if cancel_event.is_set():
            self.store.update(run_id, status="cancelled", finished_at=utc_now_iso())
            self.events.append(run_id, "run", "cancelled", message="execução cancelada")
            return
        self.store.update(run_id, status="running")
        self.events.append(run_id, "run", "running", message="execução iniciada")

        profile = load_profile(spec.profile)
        settings = apply_profile(self.settings, profile)
        language = resolve_language(spec.language, settings)
        # The run-scoped copy carries the effective language into every agent
        # prompt without mutating the app-wide Settings.
        settings = settings.model_copy(update={"output_language": language})
        run_dir = ensure_run_folder(self.data_root, run_id)
        try:
            runner = (self._runner_factory or PipelineRunner)(
                settings=settings,
                data_root=self.data_root,
            )
        except Exception as exc:  # noqa: BLE001 — construction failure is a run state
            with self._lock:
                self._cancel_events.pop(run_id, None)
            self.store.update(
                run_id, status="failed", finished_at=utc_now_iso(), error=str(exc)
            )
            self.events.append(run_id, "run", "failed", message=str(exc))
            return
        context = RunContext(
            run_id=run_id,
            run_dir=run_dir,
            settings=settings,
            topic=spec.topic.strip(),
            style=spec.style,
            mode=profile.mode if spec.profile != "normal" else spec.mode,
            language=language,
            briefing=None,
            max_perspectives=profile.max_perspectives,
            interview_turns=profile.interview_turns,
            max_sections=profile.max_sections,
            progress=self._progress(run_id),
        )
        with self._lock:
            self._contexts[run_id] = context
        if cancel_event.is_set():
            context.cancelled = True

        status = "completed"
        error: str | None = None
        try:
            runner.execute(context)
            if context.cancelled:
                status = "cancelled"
            elif context.stopped_stage is not None:
                # A typed stage failure stopped the run cleanly (e.g. the
                # scope briefing never validated). The best partial is in
                # the run folder; the honest terminal state is "failed"
                # with the specific pt-BR reason — never a fake completion.
                status = "failed"
                error = context.stopped_reason or (
                    f"a execução parou na etapa {context.stopped_stage} — veja o trace"
                )
        except Exception as exc:  # noqa: BLE001 — a job failure is a run state
            status = "failed"
            error = str(exc)
            self.events.append(run_id, "run", "failed", message=error)
        finally:
            with self._lock:
                self._contexts.pop(run_id, None)
                self._cancel_events.pop(run_id, None)
            partial_reason = context.partial.reason if context.partial is not None else None
            self.store.update(
                run_id,
                status=status,
                finished_at=utc_now_iso(),
                error=error,
                partial_reason=partial_reason,
            )
            self.events.append(
                run_id,
                "run",
                "completed" if status == "completed" else status,
                message=partial_reason or error,
            )
            self._fire_webhook(run_id, status, spec, partial_reason)

    # ---------- completion webhook (APP-07, optional) ----------

    def _fire_webhook(self, run_id: str, status: str, spec: RunSpec, partial: str | None) -> None:
        url = getattr(self.settings, "webhook_url", "")
        if not url:
            return
        payload = json.dumps(
            {
                "run_id": run_id,
                "status": status,
                "topic": spec.topic,
                "style": spec.style,
                "mode": spec.mode,
                "language": spec.language,
                "partial_reason": partial,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
                response.read()
        except Exception:
            # Webhook delivery is best-effort and never breaks the run (OUT-03).
            return
