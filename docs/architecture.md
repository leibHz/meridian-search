# Architecture

Local deep-research web app: MVC with **Flask** (application factory), custom
orchestration (no agent frameworks), running only in live mode (real LLM and
search). Diagrams in Mermaid 10.x.

## Layers (MVC)

```mermaid
flowchart TD
    subgraph APP["app/ (Flask application)"]
        V["views/: thin blueprints<br/>web.py · api.py · scheduler.py"]
        T["templates/: Jinja2<br/>base, index, run, history, settings,<br/>scheduler, report.html"]
        S["static/: app.css · report.css"]
        J["jobs.py: JobRunner<br/>(ThreadPoolExecutor, 1 job at a time)"]
        M["models/: Run, RunEvent, Schedule<br/>persistence in the model itself<br/>(no DAO, no Repository)"]
    end
    subgraph CORE["core/ (root package, pure, above app/)"]
        P["core/providers.py: abc.ABC<br/>LLMProvider / SearchProvider"]
        R["core/rules.py: live configuration check (fail-closed)"]
    end
    subgraph SVCS["services/ (talks to the outside world)"]
        SR["search.py · reading.py · images.py"]
        BG["budget.py · cache.py"]
        RP["report.py · exports.py · article.py<br/>citations.py · presets.py"]
        LV["live.py · scheduling.py · profiles.py"]
    end
    A["app/agents/: BaseAgent + agents<br/>Scope, Interview, Planner,<br/>Researcher, Reviewer, Writer, Polish"]
    V --> T
    V --> J
    V --> M
    J --> A
    A --> SVCS
    SVCS --> P
    SVCS --> CORE
```

Dependencies point **downward** in services and agents, but `core/` sits
above: it is a pure root package (zero imports of Flask, `openai`, or
`tavily`), importable by tests, controllers, JobRunner, and `create_app`
without cycles. Rationale in [decisions.md](decisions.md) (ADR-001/ADR-002).

## Pipeline (stages, implemented)

```mermaid
flowchart LR
    T["Topic"] --> SCO["Scope<br/>(≤2 questions, skip option)"]
    SCO --> INT["3 perspectives +<br/>simulated interviews"]
    INT --> PLN["Hierarchical plan<br/>+ success criteria"]
    PLN --> RND["Research rounds<br/>(search → read → extract → compress)"]
    RND --> RVW{"Reviewer: criteria<br/>met?"}
    RVW -- "no and MAX_ROUNDS<br/>not reached" --> RND
    RVW -- "yes / limit" --> WRT["Section-by-section writing<br/>with [Sx] citations"]
    WRT --> PLH["Polish<br/>(executive summary + dedupe)"]
    PLH --> VER["Verification by code<br/>(citations + images)"]
    VER --> EXP["Export (code)<br/>HTML · MD · DOCX · PDF"]
    EXP --> ART["data/runs/<id>/: trace.json,<br/>sources.json, plan.json, article.md,<br/>report.html, report.md, report.docx, report.pdf"]
```

The `verify` and `export` stages are **code** (no LLM call): the verifier
removes invalid `[Sx]`, rebuilds references using only URLs returned by
search, and normalizes image metadata; export renders the report and tries
each format independently. The stage vocabulary (`scope, interview, plan,
round, review, write, polish, verify, export`) is locked in `core/trace.py`.

## Report rendering (Phase 3)

```mermaid
flowchart LR
    MD["article.md"] --> CONV["markdown<br/>(tables, code)"]
    CONV --> SAN["nh3 sanitize<br/>(scripts/on* removed;<br/>details/summary kept)"]
    SAN --> DEC["trusted decoration<br/>callouts · tables · [Sx] · anchors"]
    DEC --> SHELL["Jinja2 shell<br/>inline CSS · TOC · stats · hero · menu"]
    SHELL --> HTML["self-contained report.html"]
    HTML --> PDF["WeasyPrint<br/>@media print"]
    MD --> MDEXP["report.md<br/>TOC + references"]
    MD --> DOCX["python-docx<br/>headings · lists · tables · images"]
```

The order is the security contract (D-01): sanitize the body first and
assemble the shell afterward. The final document is not re-sanitized. The
only `<script>` is the repository's scroll-spy; there is no `<form>` and no
external script.

## Job and SSE flow (Phase 4)

```mermaid
sequenceDiagram
    participant U as User (browser)
    participant C as Controller POST /runs
    participant J as JobRunner
    participant P as PipelineRunner
    participant D as SQLite (runs + events)
    participant SSE as GET /runs/<id>/events
    U->>C: creates run
    C->>J: enqueues job (1 at a time)
    J->>D: run pending
    J->>P: execute(ctx) with progress callback
    P->>D: event per stage transition
    U->>SSE: subscribes to stream
    SSE->>D: reads events after the cursor
    D-->>SSE: stage completed...
    SSE-->>U: real-time progress
    U->>C: POST /runs/<id>/cancel (cooperative)
    C->>J: ctx.cancelled = true
```

State and events live in SQLite (`runs`, `events`), so reloading the page does
not lose progress. SSE replays persisted events starting from `?after=<seq>`;
the client reconnects automatically and falls back to polling
`/api/v1/runs/<id>/events` if the stream drops.

## Run state machine

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running: JobRunner starts
    pending --> cancelled: cancellation before start
    running --> cancelled: cooperative flag between stages
    running --> completed: all stages
    running --> failed: non-recoverable provider error
    cancelled --> [*]
    completed --> [*]
    failed --> [*]
```

A run that reaches the budget ends **completed** with `partial_reason` filled
in, and the partial result is delivered in all formats (D-10). A non-recoverable
provider error (400/401/402/404) becomes `failed` with the specific message;
the partial report is still exported.

## The 4 OOP pillars and where they appear

| Pillar | Where it appears |
|---|---|
| Encapsulation | private internal state: counters in `BudgetGuard`, rate control in `RateLimiter`, queue/cancellation in `JobRunner`, event seq in `EventStore` |
| Abstraction | `abc.ABC` for `LLMProvider`/`SearchProvider` in `core/providers.py`; `PipelineRunner` depends on the abstractions and receives live clients (or test doubles, only in tests) via the constructor |
| Inheritance | `BaseAgent` (prompt, cache key, budget, common errors) inherited by the seven agents; composition where inheritance makes no sense |
| Polymorphism | the same `PipelineRunner` runs with `OpenAICompatibleLLM`/`TavilySearch` in production or with in-test doubles, without changing the pipeline |

## Where things live

| Responsibility | File |
|---|---|
| Flask composition + global security | `app/__init__.py`, `app/security.py` |
| Browser routes | `app/views/web.py` |
| Configuration (`meridian.json`) | `app/views/web.py` (`/settings`), `app/views/settings_form.py`, `services/configfile.py`, `meridian.schema.json` |
| Browser `APP_TOKEN` login | `app/security.py`, `app/views/web.py::authenticate_local` |
| Logging | `wsgi.py` (app log), `tools/start_local.ps1` (console logs), `tools/webhook_receiver.py` |
| JSON API v1 | `app/views/api.py` |
| Scheduling | `app/views/scheduler.py` + `services/scheduling.py` |
| Background execution | `app/jobs.py` |
| Run/event registry | `app/models/run.py`, `app/models/event.py` |
| Report rendering | `services/report.py`, `app/templates/report.html`, `app/static/report.css` |
| Exports | `services/exports.py` |
| Pipeline | `app/pipeline.py` + `app/agents/*` |
| Live providers | `services/live.py`, `services/search.py::build_live_search` |
| Fail-closed rules | `core/rules.py` |
| Single local entrypoint | `wsgi.py` (Waitress, 127.0.0.1:5000) |
| Local launcher and logs | `tools/start_local.ps1`, `tools/stop_local.ps1`, `logs/` |
| Completion webhook | `app/jobs.py::_fire_webhook`, `tools/webhook_receiver.py` |

## Without what

- **No DAO and no Repository**: models persist themselves (see ADR-001).
- **No LangChain/LangGraph/DSPy and no build-based frontend**: custom
  orchestration with threads/`ThreadPoolExecutor`; frontend with Jinja2, CSS,
  and plain JS (see ADR-002).
- **No Docker** (owner amendment 2026-10-22). The app runs in a Windows
  venv with Waitress (see ADR-005).
