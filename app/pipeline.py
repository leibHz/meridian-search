"""PipelineRunner — the composition root + 9-stage skeleton (D-08/D-13/D-15).

This is the phase's tracer bullet: the single composition root that
- builds the live providers (OpenAI-compatible LLM + Tavily search) after
  the `core.rules` configuration check: an incomplete .env raises
  `LiveDenied` with the specific pt-BR reason BEFORE anything is built.
  There is no offline mode; tests inject provider doubles (or the real
  providers) through the `llm_factory` / `search_provider` constructor seams;
- wraps every provider with plan-01 `wrap()` so the chain's guard node is
  the ONE budget-charging site per call (cache → limiter → guard.slot →
  backoff → inner);
- exposes the wrapped providers as attributes (`.search`, `.llm` dict keyed
  by the D-15 stage) — the injection seam tests use (`llm_factory`,
  `search_provider`, `assets_root` are plain constructor params, no env var);
- sequences all NINE locked D-15 stage tags in pipeline order. The
  filled slots so far: scope, interview, plan, round (the bounded
  rounds loop — researcher round → reviewer → DETERMINISTIC stop gate,
  D-06/D-10), review (the terminal stop-decision marker), write (plan
  02-05: one call per planned section from that section's notes) and
  polish (plan 02-05: TWO calls over the assembled draft — global dedupe
  + executive summary — followed by the article assembly and the
  Phase-2 manifest confirmation) and verify (plan 02-06: the CODE stage
  — deterministic citation audit + invalid-[Sx] removal + references
  rebuild + ImageService metadata normalization/persistence, ONE trace
  event with the counts, zero LLM calls); the remaining slot (export)
  raises the single typed `ScaffoldPending`, which the runner records
  as a trace event with the deterministic warning `stage pending
  implementation` and then continues the run cleanly (artifacts intact,
  exit 0). Plan 06 Fills the rest — no stage may exist outside the
  vocabulary tuple;
- carries `RunContext` with the cooperative `cancelled` flag checked at
  every stage boundary — the exact hook Phase 4's JobRunner drives;
- wires the execution mode (PIPE-07, plan 04): parallel builds the
  run-scoped inner ThreadPoolExecutor (CONCURRENCY workers) the
  researcher's tool-side I/O fans out over, with the RateLimiter idle;
  eco runs everything sequential with the limiter active (BUDG-02).

Data paths stay constructor-injected (`data_root`, default repo-relative
`data/`; tests inject temp roots — P11, no new env vars). The SQLite file
lives at `data_root/app.db` (app/db.py convention).
"""

from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path
from typing import Callable

from app.agents.interview import InterviewAgent
from app.agents.planner import PlannerAgent
from app.agents.polish import PolishAgent
from app.agents.researcher import ResearcherAgent
from app.agents.reviewer import ReviewerAgent, evaluate_stop
from app.agents.scope import ScopeAgent, ScopeStageFailure
from app.agents.writer import WriterAgent
from app.config import STAGE_MAX_TOKENS, Settings
from app.models.schemas import Briefing, EmitPlan, EmitReview
from app.models.source import SourceRegistry
from core.providers import LLMProvider, SearchProvider
from core.trace import CODE_STAGES, STAGES, TraceWriter, ensure_run_folder, generate_run_id
from services.budget import BudgetExhausted, BudgetGuard, ProviderError, RateLimiter, wrap
from services.cache import CacheService
from services.presets import KNOWN_STYLES, UnknownStyleError
from core.rules import require_live
from services.search import SearchService, build_search
from services.live import build_live_llm
from services.streaming import (
    RunCancelled,
    StreamScope,
    activate_stream,
)
from services.article import (
    assemble_article,
    confirm_full_manifest,
    confirm_phase2_manifest,
)
from services import citations
from services.images import ImageService
from services.exports import (
    R_PDF_FAILED,
    R_PDF_RECOVERY,
    ExportFailed,
    ExportStatus,
    export_docx,
    export_markdown,
    export_pdf,
)
from services.report import build_stats, render_report

# Deterministic pending-marker wording for the trace audit line (T-02-04:
# headless failures must ALWAYS be observable in the artifact).
R_PENDING = "stage pending implementation"

# Execution modes (D-13 CLI choices; mode shapes the rate limiter only).
MODES = ("parallel", "eco")

# Backoff-chain stage tag for searches (they run during the round stage).
_SEARCH_STAGE = "round"


class ScaffoldPending(Exception):
    """A registered-but-not-implemented stage slot (tracer contract).

    Plans 03–06 replace the raises with real implementations; the runner
    turns every caught pending into the observable trace warning so only
    fillable gaps remain — never architectural ones.
    """

    def __init__(self, stage: str) -> None:
        super().__init__(f"estágio {stage!r} pendente de implementação")
        self.stage = stage


@dataclass(frozen=True)
class PartialResult:
    """D-10 capped-exhaustion handoff: the rounds stopped early on the
    typed BudgetExhausted with the notes gathered so far — the write stage
    (plan 05) consumes `ctx.notes` through this flag. Artifacts written
    before the cap stay intact; the run degrades to best partial."""

    reason: str  # the explicit pt-BR warning line (also recorded in trace)


@dataclass
class RunContext:
    """Per-run state the runner and every stage agent share (D-13).

    `cancelled` is the cooperative flag checked between stage boundaries —
    Phase 4's JobRunner flips it; stages finish their current unit and the
    sequence stops cleanly (best partial result preserved).

    D-01's internal run knobs ride here (never §13 env vars, P11): the
    interview stage consumes `max_perspectives`/`interview_turns` in its
    call rhythm; `max_sections` (None = all) is consumed by the PLANNER
    cap — each lever has exactly one consumption seam.
    """

    run_id: str
    run_dir: Path
    settings: Settings
    topic: str
    style: str
    mode: str
    language: str = "pt-BR"
    briefing: Briefing | None = None
    cancelled: bool = False
    # D-01 run knobs (internal, constructor-settable; defaults = full run):
    max_perspectives: int = 3
    interview_turns: int = 2
    max_sections: int | None = None
    # Evidence domain state (plan 03): the S-id registry over sources.json,
    # the structured perspective notes the planner consumes, and the
    # validated (capped) plan the reviewer/writer inherit downstream.
    registry: SourceRegistry | None = None
    perspective_notes: list[dict] = dataclass_field(default_factory=list)
    plan: EmitPlan | None = None
    # Round state (plan 04): the accumulated research notes (each bound to
    # (source_id, sub_question) provenance — the reviewer/writer consume)
    # and the PER-RUN analyzed-url set keeping later rounds from re-reading
    # the same pages (PIPE-04).
    notes: list[dict] = dataclass_field(default_factory=list)
    analyzed_urls: set[str] = dataclass_field(default_factory=set)
    # Review state (plan 04 Task 3): the LAST validated emit_review (the
    # writer's per-section context, D-06), the rounds loop's terminal stop
    # reason, and the typed capped-exhaustion flag (D-10 partial path).
    review: EmitReview | None = None
    stop_reason: str | None = None
    partial: PartialResult | None = None
    # Typed stage-stop bookkeeping: which stage ended the run cleanly (the
    # ScopeStageFailure boundary) and its specific pt-BR reason — the
    # JobRunner turns these into the run's honest terminal state.
    stopped_stage: str | None = None
    stopped_reason: str | None = None
    # Write state (plan 02-05): the chapters the write stage produced so
    # far (best-partial inclusive) — the write→polish handoff the polish
    # stage's two passes run across.
    sections: list[str] = dataclass_field(default_factory=list)
    # Phase-4 progress hook (APP-02/APP-03): the JobRunner installs a
    # callback that mirrors every stage transition into the events table.
    # Signature: (stage, state, message, counters).
    progress: object | None = None
    # Streaming hooks (APP streamer mode): `stream_emit(event)` publishes
    # ephemeral live deltas (never persisted); `record_event(kind, stage,
    # state, payload)` persists completed-response events (kind
    # "llm_response") alongside their `responses.jsonl` artifact.
    stream_emit: object | None = None
    record_event: object | None = None
    # Live counter hook (callable `(stage, counters)`): the JobRunner
    # persists lightweight `kind="counters"` events whenever the guard
    # charges a call so the execution page updates mid-stage.
    counters_emit: object | None = None
    rounds_completed: int = 0


class PipelineRunner:
    """Composition root: config check → live providers → wrap chain → 9-stage sequence."""

    def __init__(
        self,
        *,
        settings: Settings,
        data_root: Path = Path("data"),
        llm_factory: Callable[[str], LLMProvider] | None = None,
        search_provider: SearchProvider | None = None,
        assets_root: Path | None = None,
        clock=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        """Build the providers for one run.

        Without injection the live providers are built from `settings`
        (`LiveDenied` when the .env is incomplete). `llm_factory(stage)` and
        `search_provider` replace them (tests only); `assets_root` is an
        optional folder with local image bytes for the renderer.
        """
        if llm_factory is None or search_provider is None:
            require_live(settings)
        self.settings = settings
        self.data_root = Path(data_root)
        # Optional local image-byte root (D-05): the renderer resolves
        # `images/index.json` or content-addressed files there when a hero's
        # bytes exist locally. None in production — images stay remote URLs.
        self._fixtures_root = Path(assets_root) if assets_root is not None else None
        # Injectable monotonic clock: feeds the RateLimiter AND the rounds
        # loop's HARD_TIMEOUT accounting (tests inject steppers — P4).
        self._clock = clock
        db_path = self.data_root / "app.db"
        self._cache = CacheService(db_path)
        self._guard = BudgetGuard(settings, db_path)
        # Spacing gate: `active` is flipped per run() (eco) / reset (parallel)
        # — P4-injectable clock/sleep keep tests sleep-free.
        self._limiter = RateLimiter(
            rpm=settings.requests_per_minute, clock=clock, sleep=sleep, active=False
        )
        # One wrapped LLM provider per LLM-consuming stage (D-15: every stage
        # that is NOT a code stage talks to an LLM; verify/export do not).
        self.llm: dict[str, object] = {}
        for stage in STAGES:
            if stage in CODE_STAGES:
                continue
            provider = (
                llm_factory(stage)
                if llm_factory is not None
                else build_live_llm(
                    settings, max_tokens=STAGE_MAX_TOKENS.get(stage), stage=stage
                )
            )
            self.llm[stage] = wrap(
                provider,
                self._cache,
                self._limiter,
                self._guard,
                stage=stage,
                model=f"{settings.model_for(stage)}@{settings.endpoint_for(stage)[0]}",
                store_reasoning=settings.store_reasoning,
                rpm=settings.requests_per_minute,
                clock=clock,
                sleep=sleep,
            )
        self.search = SearchService(
            search_provider if search_provider is not None else build_search(settings),
            cache=self._cache,
            guard=self._guard,
            limiter=self._limiter,
            stage=_SEARCH_STAGE,
            model=settings.model_for("round"),
            rpm=settings.requests_per_minute,
            clock=clock,
            sleep=sleep,
            search_depth=settings.search_depth,
            max_results=settings.search_max_results,
        )
        # Mode wiring observability (PIPE-07): workers of the executor the
        # LAST run used (CONCURRENCY in parallel; None in eco) — set by
        # execute() per run so tests can assert the wiring difference.
        self.last_executor_workers: int | None = None
        # The run-scoped inner executor handed to the researcher's tool-side
        # I/O fan-out (searches/reads) — never the single chat call.
        self._round_executor = None
        # Serializes appends to the run's `responses.jsonl` stream transcript.
        self._responses_lock = threading.Lock()

    # ---------- run/execute ----------

    def run(
        self,
        topic: str,
        *,
        style: str = "blog",
        mode: str = "parallel",
        language: str | None = None,
    ) -> RunContext:
        """One research run end-to-end (the CLI/test entry point).

        `topic` is opaque text (T-02-02: no shell, no eval, never a path);
        the run id is generated, never user-supplied (D-11). `language`
        defaults to `OUTPUT_LANGUAGE`; a per-run choice overrides it.
        """
        if mode not in MODES:
            raise ValueError(f"modo inválido {mode!r} — use 'parallel' ou 'eco'")
        if style not in KNOWN_STYLES:
            # PIPE-08/D-16 fail-closed: unknown styles never enter a stage
            # prompt (the typed pt-BR error lists the D-16 set).
            raise UnknownStyleError(style)
        language = (language or self.settings.output_language or "pt-BR").strip()
        if not language or len(language) > 32:
            raise ValueError("Idioma inválido.")
        self._limiter.active = mode == "eco"
        run_id = generate_run_id()
        run_dir = ensure_run_folder(self.data_root, run_id)
        ctx = RunContext(
            run_id=run_id,
            run_dir=run_dir,
            settings=self.settings,
            topic=topic,
            style=style,
            mode=mode,
            language=language,
        )
        return self.execute(ctx)

    def execute(self, ctx: RunContext) -> RunContext:
        """Run the stage sequence honoring the cooperative cancel flag.

        The cancel check sits between EVERY stage boundary (before each
        dispatch): cancelling stops the remainder cleanly with the trace
        and run folder intact — the Phase-4 JobRunner hook. A typed stage
        failure (e.g. ScopeStageFailure) ends the run at the same boundary
        — best partial result preserved, artifacts intact, never a crash.

        Mode wiring (PIPE-07, plan-04 Task 2): parallel mode builds the
        INNER ThreadPoolExecutor (CONCURRENCY workers) the researcher's
        tool-side I/O fans out over; eco mode runs everything sequential
        with the plan-01 RateLimiter active (BUDG-02 — `run()` flips the
        limiter per mode). The executor is run-scoped: created here, shut
        down when the stage sequence ends.
        """
        workers = self.settings.concurrency if ctx.mode == "parallel" else None
        self.last_executor_workers = workers
        executor_cm = (
            ThreadPoolExecutor(max_workers=workers)
            if workers is not None
            else nullcontext(None)
        )
        scope = StreamScope(
            run_id=ctx.run_id,
            emit_live=ctx.stream_emit,  # type: ignore[arg-type]
            is_cancelled=lambda: bool(ctx.cancelled),
            persist=lambda payload: self._persist_llm_response(ctx, payload),
            show_thinking=bool(getattr(ctx.settings, "show_thinking", True)),
            store_reasoning=bool(getattr(ctx.settings, "store_reasoning", False)),
        )
        previous_on_change = self._guard.set_on_change(
            lambda stage: self._emit_counters(ctx, stage)
        )
        try:
            with executor_cm as executor:
                self._round_executor = executor
                with TraceWriter(ctx.run_dir / "trace.json") as trace:
                    # The search service records its provider name into THIS run's
                    # trace metadata on every return (LLM-08; D-11 model field).
                    self.search.trace = trace
                    with activate_stream(scope):
                        for stage in STAGES:
                            if ctx.cancelled:
                                break
                            self._emit_progress(ctx, stage, "running")
                            try:
                                ok = self._dispatch(ctx, stage, trace)
                            except RunCancelled:
                                ctx.cancelled = True
                                break
                            if not ok:
                                self._emit_progress(
                                    ctx, stage, "failed",
                                    ctx.stopped_reason
                                    or "stage ended early — see the trace",
                                )
                                break
                            self._emit_progress(ctx, stage, "done")
        finally:
            self._guard.set_on_change(previous_on_change)
        return ctx

    def _persist_llm_response(self, ctx: RunContext, payload: dict) -> None:
        """Persist one completed LLM response (responses.jsonl + event).

        Response text and tool calls are always saved; reasoning is present
        only when `store_reasoning` was enabled (the scope already stripped
        it otherwise). Live thinking deltas are never persisted here.
        """
        line = json.dumps(payload, ensure_ascii=False, default=str)
        try:
            with self._responses_lock:
                path = Path(ctx.run_dir) / "responses.jsonl"
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        except OSError:
            pass
        if ctx.record_event is not None:
            try:
                ctx.record_event(  # type: ignore[operator]
                    "llm_response",
                    str(payload.get("stage", "")),
                    "done",
                    payload,
                )
            except Exception:
                # Event persistence must never break a research run (D-10).
                pass

    def _counters_snapshot(self, ctx: RunContext) -> dict:
        return {
            "rounds": int(ctx.rounds_completed),
            "queries": int(getattr(self.search, "queries", 0) or 0),
            "urls": len(ctx.analyzed_urls),
            "calls": int(self._guard.snapshot().get("run_llm_calls", 0)),
        }

    def _emit_counters(self, ctx: RunContext, stage: str) -> None:
        """Publish a live counter update as soon as a call is charged."""
        if ctx.counters_emit is None:
            return
        counters = self._counters_snapshot(ctx)
        try:
            ctx.counters_emit(stage, counters)  # type: ignore[operator]
        except Exception:
            # Progress reporting must never break a research run (D-10).
            return

    def _emit_progress(
        self,
        ctx: RunContext,
        stage: str,
        state: str,
        message: str | None = None,
    ) -> None:
        """Mirror one stage transition to the JobRunner's event sink."""
        if ctx.progress is None:
            return
        counters = self._counters_snapshot(ctx)
        try:
            ctx.progress(stage, state, message, counters)  # type: ignore[operator]
        except Exception:
            # Progress reporting must never break a research run (D-10).
            return

    # ---------- stage slots ----------

    def _dispatch(
        self, ctx: RunContext, stage: str, trace: TraceWriter
    ) -> bool:
        """Execute one stage slot; False = the run ends cleanly HERE.

        A typed pending becomes the observable trace warning and the run
        continues (fillable gap); a typed ScopeStageFailure was already
        recorded by the agent (warning in the scope event) — the runner
        only honors the clean stop.
        """
        try:
            if stage == "scope":
                self._run_scope(ctx, trace)
            elif stage == "interview":
                self._run_interview(ctx, trace)
            elif stage == "plan":
                self._run_plan(ctx, trace)
            elif stage == "round":
                self._run_rounds(ctx, trace)
            elif stage == "review":
                self._run_review(ctx, trace)
            elif stage == "write":
                self._run_write(ctx, trace)
            elif stage == "polish":
                self._run_polish(ctx, trace)
            elif stage == "verify":
                self._run_verify(ctx, trace)
            elif stage == "export":
                self._run_export(ctx, trace)
            else:
                raise ScaffoldPending(stage)
        except ScopeStageFailure as error:
            ctx.stopped_stage = stage
            ctx.stopped_reason = getattr(error, "reason", None) or str(error)
            return False
        except ProviderError as error:
            # Non-retryable provider failure (400/401/402/404): the specific
            # pt-BR message becomes the run's partial reason, the best
            # partial result is still exported, and the run ends cleanly.
            self._record_provider_failure(ctx, trace, stage, error)
            self._run_export(ctx, trace)
            return False
        except ScaffoldPending:
            trace.emit(stage, model="", calls=0, est_tokens=0, duration_ms=0, warning=R_PENDING)
        return True

    def _run_scope(self, ctx: RunContext, trace: TraceWriter) -> None:
        """The one real stage of this phase (prompt → ScopeAgent → chain).

        D-10 partial path: a typed BudgetExhausted from the chain (the
        scope call is the FIRST charged call of the run) is caught at this
        stage boundary — the explicit cap line lands in trace, the typed
        partial flag rides the context, and the sequence continues. The
        briefing STAYS None (the assignment lives INSIDE the try) so the
        planner's best-partial falls back to the topic deterministically.
        """
        agent = ScopeAgent(
            stage="scope",
            settings=self.settings,
            llm=self.llm["scope"],
            trace=trace,
            cache=self._cache,
            parallel_tool_calls=ctx.mode != "eco",
        )
        try:
            agent.run({"topic": ctx.topic, "style": ctx.style})
            ctx.briefing = agent.briefing
        except BudgetExhausted as error:
            self._record_budget_partial(ctx, trace, "scope", error)

    def _run_interview(self, ctx: RunContext, trace: TraceWriter) -> None:
        """The 3×2 simulated interview (PIPE-02): grounded turns feed the
        source registry; structured perspective notes land on the context.

        D-10 partial path: a typed BudgetExhausted from the chain (the
        per-run LLM cap or the SEARCH wall tripped by a grounding query)
        is caught at this stage boundary — the explicit cap line lands in
        trace, the typed partial flag rides the context, the COMPLETED
        turns survive (the agent's stage-so-far accumulator), and the
        sequence continues to the planner.
        """
        if ctx.registry is None:
            ctx.registry = SourceRegistry(ctx.run_dir)  # defensive bootstrap
        agent = InterviewAgent(
            stage="interview",
            settings=self.settings,
            llm=self.llm["interview"],
            trace=trace,
            cache=self._cache,
            search=self.search,
            registry=ctx.registry,
            topic=ctx.topic,
            briefing=ctx.briefing,
            max_perspectives=ctx.max_perspectives,
            interview_turns=ctx.interview_turns,
            parallel_tool_calls=ctx.mode != "eco",
        )
        try:
            ctx.perspective_notes = agent.run()
        except BudgetExhausted as error:
            self._record_budget_partial(ctx, trace, "interview", error)
            # The stage-so-far state survives the wall: the turns that
            # COMPLETED before it (the tripping turn never completed).
            ctx.perspective_notes = list(agent.turn_notes)

    def _run_plan(self, ctx: RunContext, trace: TraceWriter) -> None:
        """The planner stage (PIPE-03): forced emit_plan → plan.json.

        Immediately after plan.json is persisted, the runner echoes the
        outline (titles in order) + subquestions + success criteria as one
        concise pt-BR console block — PIPE-03's headless display, visible
        through the CLI path before any research round (D-13: the same
        PipelineRunner pytest drives).

        D-10 partial path: a typed BudgetExhausted from the chain (the
        planner's entry charge hitting a cap) is caught at this stage
        boundary — the explicit cap line lands in trace, the typed partial
        flag rides the context, and the plan degrades to the agent's
        deterministic BEST-PARTIAL plan (public seam: `best_partial_plan`).
        The existing tail then runs for that partial plan exactly as it
        runs for a complete one — the planner slot is never unset, the
        partial plan is persisted to plan.json and echoed.
        """
        agent = PlannerAgent(
            stage="plan",
            settings=self.settings,
            llm=self.llm["plan"],
            trace=trace,
            cache=self._cache,
            briefing=ctx.briefing,
            topic=ctx.topic,
            perspective_notes=ctx.perspective_notes,
            max_sections=ctx.max_sections,
            parallel_tool_calls=ctx.mode != "eco",
        )
        try:
            plan = agent.run()
        except BudgetExhausted as error:
            self._record_budget_partial(ctx, trace, "plan", error)
            plan = agent.best_partial_plan()
        ctx.plan = plan  # the planning context sits on RunContext BEFORE rounds
        plan_path = ctx.run_dir / "plan.json"
        plan_path.write_text(
            json.dumps(plan.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(self._plan_echo(plan))

    @staticmethod
    def _plan_echo(plan: EmitPlan) -> str:
        """One concise pt-BR block: outline titles in order + subquestions +
        success criteria (PIPE-03's headless display of the plan)."""
        lines = [f"Plano da pesquisa — {plan.objective}", "Critérios de sucesso:"]
        for criterion in plan.success_criteria:
            lines.append(f"- {criterion}")
        if not plan.success_criteria:
            lines.append("- (nenhum critério — plano parcial)")
        lines.append("Seções:")
        for index, section in enumerate(plan.outline.sections, start=1):
            lines.append(f"{index}. {section.title}")
            if section.subquestions:
                lines.append(f"   Subperguntas: {'; '.join(section.subquestions)}")
        return "\n".join(lines)

    def _dump_notes(self, ctx: RunContext) -> None:
        """Persist the accumulated notes as a run artifact (audit trail for
        the write stage's section matching — the owner's first live test
        surfaced that notes were invisible once consumed, so the round's
        output now lands on disk after every round). Best-effort: the notes
        live on ctx regardless; an OSError here never crashes the run."""
        try:
            (ctx.run_dir / "notes.json").write_text(
                json.dumps(ctx.notes, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _run_rounds(self, ctx: RunContext, trace: TraceWriter) -> None:
        """The bounded rounds loop (PIPE-04 + PIPE-05, plan-04 Task 3):
        researcher round → reviewer → DETERMINISTIC stop gate, repeated.

        Stop conditions (D-06, pure code — never the LLM): all criteria
        met, MAX_ROUNDS reached, or the cumulative researcher-round
        duration reaching HARD_TIMEOUT (the injected clock keeps tests
        sleep-free). The terminal reason lands on `ctx.stop_reason` and
        is recorded by the review slot's marker event (T-02-04).

        D-10 partial path: a typed BudgetExhausted raised mid-round (the
        plan-01 guard's cap) stops round scheduling IMMEDIATELY — the
        explicit warning line goes to trace, the typed `PartialResult`
        flag rides the context, artifacts written so far stay intact,
        and the run proceeds toward writing on the notes gathered. The
        FIRST cap line of the run wins as the partial reason: a wall
        tripped earlier (scope/interview/plan) keeps its own wording and
        this one is only the boundary's own warning event.
        """
        if ctx.registry is None:
            ctx.registry = SourceRegistry(ctx.run_dir)  # defensive bootstrap
        max_rounds = max(int(ctx.settings.max_rounds), 1)
        hard_timeout_ms = max(int(ctx.settings.hard_timeout), 1) * 1000
        rounds_ms = 0
        round_index = 1
        page_reader = None  # shared per-run page cache across rounds
        while True:
            if ctx.cancelled:
                return  # cooperative cancel between rounds (Phase-4 hook)
            round_started = self._clock()
            try:
                agent = ResearcherAgent(
                    stage="round",
                    settings=self.settings,
                    llm=self.llm["round"],
                    trace=trace,
                    cache=self._cache,
                    search=self.search,
                    registry=ctx.registry,
                    plan=ctx.plan,
                    known_notes=ctx.notes,
                    round_index=round_index,
                    style_preset=ctx.style,
                    reader=page_reader,
                    executor=self._round_executor,
                    parallel_tool_calls=ctx.mode != "eco",
                )
                page_reader = agent.page_reader
                ctx.notes.extend(agent.run_round(analyzed_urls=ctx.analyzed_urls))
                self._dump_notes(ctx)
                reviewer = ReviewerAgent(
                    stage="review",
                    settings=self.settings,
                    llm=self.llm["review"],
                    trace=trace,
                    cache=self._cache,
                    plan=ctx.plan,
                    known_notes=ctx.notes,
                    round_index=round_index,
                    style_preset=ctx.style,
                    registry=ctx.registry,
                    include_images=getattr(ctx.settings, "include_images", True),
                    parallel_tool_calls=ctx.mode != "eco",
                )
                ctx.review = reviewer.run_review()
            except BudgetExhausted as error:
                # D-10: stop scheduling; explicit warning + typed partial
                # flag; artifacts intact; the sequence continues to writing.
                # The shared recorder keeps the FIRST cap line as the
                # partial reason (a later boundary's exhaustion is the SAME
                # wall, not a new cause) — the same posture as the
                # write/polish arms (plan 02-08: one partial, one cause).
                self._dump_notes(ctx)
                self._record_budget_partial(ctx, trace, "round", error)
                return
            rounds_ms += max(int((self._clock() - round_started) * 1000), 0)
            ctx.rounds_completed = round_index
            # Coverage-aware measuring stick (T-02-02, plan 02-07): the
            # planned titles ride the gate so only a review that covers
            # EXACTLY the planned sections can satisfy the met branch.
            # PIPE-03's plan outline is the authority; no plan → None keeps
            # the era-neutral old semantics (the met branch then needs only
            # all-met-criteria coverage of whatever was reviewed).
            planned_sections = (
                None
                if ctx.plan is None
                else frozenset(section.title for section in ctx.plan.outline.sections)
            )
            stop, reason = evaluate_stop(
                ctx.review,
                round_index=round_index,
                max_rounds=max_rounds,
                rounds_ms=rounds_ms,
                hard_timeout_ms=hard_timeout_ms,
                planned_sections=planned_sections,
            )
            if stop:
                ctx.stop_reason = reason
                return
            round_index += 1

    def _run_review(self, ctx: RunContext, trace: TraceWriter) -> None:
        """The review slot records the rounds loop's TERMINAL decision as
        one trace event (T-02-04): the deterministic stop reason — or the
        capped-exhaustion partial reason when the budget ended the rounds.
        The per-round reviewer calls already emitted their own events
        inside the loop; this marker is the pipeline-level stop record."""
        reason = ctx.stop_reason or (ctx.partial.reason if ctx.partial else None)
        if reason is None:
            raise ScaffoldPending("review")  # rounds never reached a decision
        trace.emit(
            "review",
            model="",
            calls=0,
            est_tokens=0,
            duration_ms=0,
            warning=reason,
        )

    def _run_write(self, ctx: RunContext, trace: TraceWriter) -> None:
        """The write stage (PIPE-06, plan 02-05): one call per planned
        section, each from THAT section's notes only, chapters appending
        to the article.md draft inside the run folder.

        D-10 partial path: the typed BudgetExhausted from the chain (a
        cap already exhausted by the rounds, or one that trips mid-write)
        is caught at this stage boundary — chapters written so far stay
        persisted, the explicit cap line lands in trace, and the run
        continues toward polish/assembly (never a crash)."""
        if ctx.registry is None:
            ctx.registry = SourceRegistry(ctx.run_dir)  # defensive bootstrap
        agent = WriterAgent(
            stage="write",
            settings=self.settings,
            llm=self.llm["write"],
            trace=trace,
            cache=self._cache,
            plan=ctx.plan,
            briefing=ctx.briefing,
            topic=ctx.topic,
            review=ctx.review,
            notes=ctx.notes,
            style_preset=ctx.style,
            artifacts_dir=ctx.run_dir,
            parallel_tool_calls=ctx.mode != "eco",
        )
        try:
            agent.run()
        except BudgetExhausted as error:
            self._record_budget_partial(ctx, trace, "write", error)
        # The write→polish handoff: chapters written so far (best-partial
        # inclusive — a mid-write cap leaves the completed chapters).
        ctx.sections = agent.sections

    def _run_polish(self, ctx: RunContext, trace: TraceWriter) -> None:
        """The polish stage (PIPE-06 end, plan 02-05 Task 3): TWO calls over
        the assembled draft — global dedupe, then the executive summary —
        followed by the article assembly and the Phase-2 manifest
        confirmation (BUDG-03).

        D-10 partial path: a typed BudgetExhausted from either pass is
        caught at this stage boundary and recorded; the assembly then
        proceeds on whatever state survived (the raw chapters when the
        dedupe call died, no summary when the summary call died) so
        article.md ALWAYS lands — never a crash, never a missing
        manifest artifact.

        Manifest completion: after polish+assembly the runner confirms
        the complete Phase-2 artifact set (trace.json, sources.json,
        plan.json, article.md) exists in data/runs/<id>/ and records the
        closing trace event — the hook Phase-3's export stage extends
        with the report.* files (the export stage tag itself stays
        reserved/unused in Phase 2 per D-15)."""
        if ctx.registry is None:
            ctx.registry = SourceRegistry(ctx.run_dir)  # defensive bootstrap
        agent = PolishAgent(
            stage="polish",
            settings=self.settings,
            llm=self.llm["polish"],
            trace=trace,
            cache=self._cache,
            briefing=ctx.briefing,
            topic=ctx.topic,
            sections=ctx.sections,
            style_preset=ctx.style,
            parallel_tool_calls=ctx.mode != "eco",
        )
        try:
            agent.run()
        except BudgetExhausted as error:
            self._record_budget_partial(ctx, trace, "polish", error)
        # Assembly ALWAYS runs: the polished draft when the passes
        # completed, else the raw chapters (best partial); the summary
        # when the second pass completed, else no lead block.
        body = agent.polished_sections or "\n\n".join(ctx.sections)
        # Per-section media (charts + cited-source images) is expanded by
        # CODE: the model only marks data; SVG/figures are built here.
        from services.media import process_chapters

        body, media_warnings = process_chapters(
            body,
            ctx.registry,
            ctx.run_dir,
            images_enabled=getattr(ctx.settings, "include_images", True),
        )
        assemble_article(
            ctx.briefing,
            body,
            ctx.registry,
            ctx.run_dir,
            executive_summary=agent.executive_summary,
            topic=ctx.topic,
        )
        missing = confirm_phase2_manifest(ctx.run_dir)
        trace.emit(
            "polish",
            model="",
            calls=0,
            est_tokens=0,
            duration_ms=0,
            warning="; ".join(
                media_warnings + (["manifesto incompleto: " + ", ".join(missing)] if missing else [])
            )
            or None,
        )

    def _run_verify(self, ctx: RunContext, trace: TraceWriter) -> None:
        """The verify stage (plan 02-06, SRC-03/SRC-04/D-14 — a CODE stage:
        NO LLM calls, zero budget charge): the deterministic citation
        audit + invalid-[Sx] removal + references rebuild over the
        assembled article, then the ImageService metadata pass with the
        normalized `(url, caption, credit_url)` entries written back
        into sources.json through the registry (SC3 persistence).

        ONE trace event closes the stage with the counts in the D-11
        `model` metadata field (the search-events precedent — the locked
        field set has no free-form slot): citations seen/valid/removed
        and images normalized/rejected. Every removal and rejection
        rides the event's warning (one pt-BR line each, T-02-04) so the
        audit's decisions are always observable artifacts (T-02-04
        repudiation posture). Never a crash: the stage degrades to a
        warning line when the article is missing.
        """
        started = time.perf_counter()
        if ctx.registry is None:
            ctx.registry = SourceRegistry(ctx.run_dir)  # defensive bootstrap
        warnings: list[str] = []
        total_citations = 0
        valid_citations = 0
        removed_citations = 0
        article_path = ctx.run_dir / "article.md"
        if article_path.is_file():
            article = article_path.read_text(encoding="utf-8")
            audit = citations.verify(article, ctx.registry)
            total_citations = audit.total_occurrences
            valid_citations = audit.valid_count
            removed_citations = audit.invalid_count
            if audit.invalid_occurrences:
                result = citations.strip_invalid_citations(article, ctx.registry)
                article = result.text
                warnings.extend(result.warnings)
            # References rebuilt EXCLUSIVELY from registry rows (returned
            # URLs, registration order, titles) — replaces the previous
            # block, never twins it (SRC-03).
            article = citations.rebuild_references(article, ctx.registry)
            tmp = article_path.with_name(article_path.name + ".tmp")
            tmp.write_text(article, encoding="utf-8")
            os.replace(tmp, article_path)  # atomic: readers never see half
        else:
            warnings.append(
                "artigo ausente na verificação — auditoria de citações ignorada"
            )
        # Image metadata: validate/normalize every registry row's raw
        # entries and persist the survivors through the registry (SC3).
        service = ImageService()
        images_ok = 0
        images_rejected = 0
        for source in ctx.registry.list():
            normalized, image_warnings = service.validate_source(source)
            ctx.registry.apply_normalized_images(source.id, normalized)
            images_ok += len(normalized)
            images_rejected += len(image_warnings)
            warnings.extend(image_warnings)
        duration_ms = max(int((time.perf_counter() - started) * 1000), 0)
        trace.emit(
            "verify",
            model=(
                f"citations={total_citations}/valid={valid_citations}"
                f"/removed={removed_citations}; images={images_ok}"
                f"/rejected={images_rejected}"
            ),
            calls=0,
            est_tokens=0,
            duration_ms=duration_ms,
            warning="; ".join(warnings) if warnings else None,
        )

    def _run_export(self, ctx: RunContext, trace: TraceWriter) -> None:
        """The export stage (plan 03, REPT-01..10 — a CODE stage).

        Renders the self-contained `report.html` from the run's artifacts and
        writes the sibling exports (`report.md`, `report.docx`, `report.pdf`)
        with per-artifact status recorded in ONE trace event (D-08: artifact
        name in `model`, status in `warning`). The document string is built
        FIRST with every export marked available — the PDF is generated from
        that same string — and `report.html` is written LAST with the final
        availability flags, so the menu never contains a dead link.

        Never a crash: any export failure is a typed status + warning, and
        the missing-Pango case degrades the PDF to the locked copy plus the
        print-from-browser recovery line while HTML/MD/DOCX still generate
        (D-08/D-10). Runs that stopped degraded still export — the partial
        result is deliverable in every format.
        """
        started = time.perf_counter()
        article_path = ctx.run_dir / "article.md"
        article = article_path.read_text(encoding="utf-8") if article_path.is_file() else ""
        sources = ctx.registry.list() if ctx.registry is not None else []
        stats = build_stats(ctx, self.search.provider_name)
        partial_reason = ctx.partial.reason if ctx.partial is not None else None
        warnings: list[str] = []
        statuses: list[ExportStatus] = []
        available = {"pdf": True, "docx": True, "md": True, "html": True}

        common = dict(
            article_markdown=article,
            sources=sources,
            preset=ctx.style,
            stats=stats,
            partial_reason=partial_reason,
            run_id=ctx.run_id,
            run_dir=ctx.run_dir,
            fixtures_root=self._fixtures_root,
            images_enabled=getattr(ctx.settings, "include_images", True),
            language=ctx.language,
        )
        # 1) the export-source document: every artifact is marked available
        document = render_report(**common)

        # 2) Markdown
        try:
            export_markdown(ctx.run_dir, sources=sources, stats=stats)
            statuses.append(ExportStatus("md", True, "report.md"))
        except Exception as error:  # noqa: BLE001 — export failure degrades
            available["md"] = False
            statuses.append(ExportStatus("md", False, "Não foi possível gerar o Markdown."))
            warnings.append(
                "Não foi possível gerar o Markdown. O relatório em HTML está disponível. "
                f"Causa: {error}"
            )

        # 3) DOCX
        try:
            export_docx(
                ctx.run_dir,
                sources=sources,
                stats=stats,
                fixtures_root=self._fixtures_root,
            )
            statuses.append(ExportStatus("docx", True, "report.docx"))
        except Exception as error:  # noqa: BLE001 — export failure degrades
            available["docx"] = False
            statuses.append(ExportStatus("docx", False, "Não foi possível gerar o DOCX."))
            warnings.append(
                "Não foi possível gerar o DOCX. O relatório em HTML está disponível. "
                f"Causa: {error}"
            )

        # 4) PDF (WeasyPrint over the SAME document string)
        try:
            export_pdf(ctx.run_dir, document)
            statuses.append(ExportStatus("pdf", True, "report.pdf"))
        except ExportFailed as error:
            available["pdf"] = False
            statuses.append(ExportStatus("pdf", False, R_PDF_FAILED))
            warnings.append(error.message)
            warnings.append(R_PDF_RECOVERY)

        # 5) the final document with the real availability flags, written last
        final_document = render_report(**common, exports=available)
        html_path = ctx.run_dir / "report.html"
        tmp = html_path.with_name(html_path.name + ".tmp")
        tmp.write_text(final_document, encoding="utf-8")
        os.replace(tmp, html_path)  # atomic: readers never see half a file
        statuses.append(ExportStatus("html", True, "report.html"))

        missing, degraded = confirm_full_manifest(ctx.run_dir)
        if missing:
            warnings.append("manifesto incompleto: " + ", ".join(missing))
        if degraded:
            warnings.append("PDF ausente (degradação prevista) — " + R_PDF_RECOVERY)

        duration_ms = max(int((time.perf_counter() - started) * 1000), 0)
        trace.emit(
            "export",
            model="; ".join(status.label() for status in statuses),
            calls=0,
            est_tokens=0,
            duration_ms=duration_ms,
            warning="; ".join(warnings) if warnings else None,
        )

    def _record_provider_failure(
        self, ctx: RunContext, trace: TraceWriter, stage: str, error: ProviderError
    ) -> None:
        """Record a non-retryable provider failure as the run's partial cause.

        The FIRST provider error wins as `ctx.partial.reason` (a later stage
        would fail on the same misconfiguration); the message is the specific
        pt-BR line from the taxonomy (what happened + what to do), so the
        trace and the exported report both carry it (RUNT-04, D-10).
        """
        if ctx.partial is None:
            ctx.partial = PartialResult(reason=str(error))
        trace.emit(
            stage,
            model="",
            calls=0,
            est_tokens=0,
            duration_ms=0,
            warning=str(error),
        )

    def _record_budget_partial(
        self, ctx: RunContext, trace: TraceWriter, stage: str, error: BudgetExhausted
    ) -> None:
        """The stage-boundary D-10 record for a budget wall inside write/
        polish: the FIRST cap line wins as the typed partial reason (a
        later boundary's exhaustion is the same wall, not a new cause),
        and the explicit warning is ALWAYS observable in the artifact."""
        if ctx.partial is None:
            ctx.partial = PartialResult(reason=str(error))
        warning = str(error)
        cause = getattr(error, "cause", None)
        if cause is not None:
            # The generic retry-exhausted line must name the REAL last error
            # (e.g. the 429 body), or a live failure is undiagnosable.
            warning = f"{warning} — causa: {type(cause).__name__}: {cause}"[:500]
        trace.emit(
            stage,
            model="",
            calls=0,
            est_tokens=0,
            duration_ms=0,
            warning=warning,
        )
