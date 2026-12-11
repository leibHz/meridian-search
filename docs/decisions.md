# Decisions

Architecture decision record in ADR format. Each item uses the
Field/Content table. New decisions go here (in increasing order), never
scattered in prose.

## ADR-001: MVC without DAO and without Repository

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-10-22 |
| Context | Prompt §2 mandates MVC with Flask and explicitly forbids a DAO/Repository layer. The application has a single local user; abstracting persistence would add indirection without need. |
| Decision | Pydantic models/entities persist **inside the model itself** (SQLite). Controllers use the models directly; there is no `class FooDao` and no repositories. |
| Consequences | Fewer layers and less dead code; changing the persistence mechanism would require editing the models. That is accepted because SQLite is fixed by the owner. Tests access the models the way controllers do. |

## ADR-002: No agent frameworks and no build-based frontend

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-10-22 |
| Context | The pipeline is a small, visible loop (scope → interviews → plan → rounds → review → writing → polish). LangChain/LangGraph/DSPy would bring their own orchestration and constantly moving dependencies; npm/bundlers are forbidden by prompt §2. |
| Decision | Custom orchestration with `ThreadPoolExecutor`/threads, clients via the official `openai` SDK, and validation with Pydantic. Frontend: Jinja2 + CSS + plain JavaScript, no build. |
| Consequences | Loops and limits explicit in our code (readable and testable); forgoing ready-made framework utilities; zero frontend toolchain. |

## ADR-003: Offline-first golden rules (the three live conditions, superseded by ADR-011)

| Field | Content |
|---|---|
| Status | Superseded by ADR-011 (2026-11-30) |
| Date | 2026-10-22 |
| Context | Prompt §0: during all construction and all tests the system runs 100% offline (FakeLLM, FakeSearch, `fixtures/`); any network attempt in a test must fail (pytest with sockets blocked). |
| Decision | Live mode requires **all three conditions at once**: `APP_MODE=live`, `ALLOW_LIVE=true`, and explicit confirmation in the interface. The owner's exact words, never paraphrased: "Estou ciente de que isso usa a cota da API" [I am aware that this uses the API quota]. Without all three, the system remains offline. The single check point is `core/rules.py` (fail-closed). |
| Consequences | The build never touches the network; the central lock is contract-testable; the owner runs the only live test (Phase 5). Fails closed on any condition that is absent, empty, or unexpected. |

## ADR-004: Any-model rule in live (owner amendment)

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-10-22 |
| Context | The original lock in prompt §0.5 fixed `minimax/minimax-m3.1-flash:free` as the only accepted model when `LLM_BASE_URL` pointed to OpenRouter. On **2026-10-22** the owner amended the rule: in live mode **any** OpenRouter model is valid. |
| Decision | The per-model lock is **superseded** by the owner's 2026-10-22 amendment. Security now = shape validation: `LLM_MODEL` must be non-empty in the `vendor/model` format; empty refuses live with a clear message; any printable string in the `vendor/model` format is accepted. |
| Consequences | Validation lives in `core/rules.py` at live time (not in Pydantic Settings). The §0.5 history remains recorded here and in `llm-integration.md` as an audit trail. |

## ADR-005: Single-process invariant (Waitress, no Docker)

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-10-22 |
| Context | Job state, SSE, and cache live in SQLite within a single process; multiple WSGI workers would duplicate that state and break consistency. Owner amendment 2026-10-22: **no Docker**, with local execution in a Windows venv. |
| Decision | Local server = threaded **Waitress** with 1 worker (single-process invariant; replaces the Gunicorn from the original text). There is 1 job at a time (`JobRunner` + `ThreadPoolExecutor`); economy mode runs sequentially. |
| Consequences | No coordination between processes; cache and events are simple. Capacity is limited by design (local single-user tool). The Docker packaging from prompt §8 is historical record, not policy. |

## ADR-006: Citations verified by code, never by LLM

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-10-22 |
| Context | Citations are the product's core of trust: every `[Sx]` citation must exist in the source registry, and the references section may only contain URLs actually returned by search. |
| Decision | The verifier is **deterministic code**: S-ids assigned by code at extraction time; verification runs **per section and after polishing**; invalid citations are removed and logged; ids are never renumbered. The LLM does not validate citations. |
| Consequences | Auditable trust (tests cover the verifier); zero validation cost relative to the LLM; writers must consume only notes with valid S-ids. |

## ADR-007: Sanitize the body before assembling the report shell

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-11-27 |
| Context | The report is a self-contained HTML that mixes LLM-generated prose (untrusted) with repository CSS/JS (trusted). Re-sanitizing the final document would erase the scroll-spy and kill section highlighting. |
| Decision | Mandatory order: markdown → HTML → `nh3` (scripts/`on*` removed, `<details>`/`<summary>` kept) → **then** the trusted shell (inline CSS, index JS, TOC, menu, hero, stats) is assembled. The final document is not re-sanitized. |
| Consequences | The only `<script>` is the repository's; there is no `<form>` and no external script. The callout class is emitted by code, never by the body. The Phase 4 CSP allows inline only for system-generated content. |

## ADR-008: Live providers and provider error taxonomy

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-11-27 |
| Context | The live gate existed since Phase 1, but the live path only arrives in Phase 5. Provider errors must not become a traceback or erase the partial result. |
| Decision | `services/live.py` implements `OpenAICompatibleLLM` (Chat Completions, `extra_body={"reasoning": {"enabled": True}}` per stage) and `build_live_llm`, both calling `require_live` **before** importing/constructing the SDK. HTTP status becomes: 429/5xx → retryable errors (bounded backoff); 400/401/402/404 → `ProviderRequestError` with a specific pt-BR message. `PipelineRunner` fails closed when the model or keys are missing, with no fallback to simulated data. |
| Consequences | The owner sees "what happened and what to do"; the run ends with the best partial result and artifacts. Secrets stay in the environment or `.env`, never in the JSON or traces; unit tests use in-test doubles, and live tests spend real quota. |

## ADR-009: Local security without a form framework

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-11-27 |
| Context | The app is local (127.0.0.1, one user), but CSRF, tokens, and path confinement remain mandatory. Adding Flask-WTF would introduce a dependency and a global secret for a single form. |
| Decision | Per-session CSRF implemented in `app/security.py` (`secrets.token_hex(32)`, constant-time comparison), required on every write; optional `APP_TOKEN` on the entire API and on writes, with a signed-session fingerprint for the browser and a loopback-only `/auth/local` login; in-memory `AppRateLimiter` (10/60 s) on creation routes; `MAX_CONTENT_LENGTH=1 MB`; downloads confined to `data/runs/<id>/` with an artifact allow-list; dedicated CSP for the report. |
| Consequences | Zero new dependencies, auditable posture in one file, installed once in `create_app` (no blueprint can forget). Tests cover CSRF, token, traversal, rate limit, and body limit. |

## ADR-010: Offline-only scheduling and fixture-based demo (superseded by ADR-011)

| Field | Content |
|---|---|
| Status | Superseded by ADR-011 (2026-11-30) |
| Date | 2026-11-27 |
| Context | A scheduled job has no operator present to confirm API quota usage, and the live confirmation token is short by design. |
| Decision | `ScheduleService` refuses any live profile and any creation when live is authorized in the process; jobs use the same `JobRunner` as the form, in offline mode. The first opening seeds a demo report from `fixtures/demo` (complete happy-path tree), so the product opens working without configuration. |
| Consequences | The live test is always manual and explicit; the scheduler never spends quota. The demo is a real offline run, not static HTML. |

## ADR-011: Live mode only (removal of offline mode/FakeLLM)

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-11-30 |
| Context | Offline mode (FakeLLM/FakeSearch over `fixtures/`) existed for the build and tests, but it started getting in the way of real use: a simulated demo report, scheduling unable to use the real LLM, and a three-condition gate (`APP_MODE`, `ALLOW_LIVE`, per-run confirmation). |
| Decision | The app runs only in live mode. `APP_MODE`, `ALLOW_LIVE`, the per-run confirmation (`itsdangerous` token), and the first-opening demo were removed. `core/rules.py` became a configuration check (the model, the LLM key, and the selected search provider's key or URL) that refuses the run with the specific reason. `FakeLLM`/`FakeSearch` left the application; `PipelineRunner` receives providers by injection (`llm_factory`, `search_provider`). Scheduling now accepts any profile. |
| Consequences | Every run, including scheduled ones, spends real quota; the daily and per-run limits are the only protection. Without the keys the app opens but refuses to research. Supersedes ADR-010 and the Phase 1 three-condition gate. |

## ADR-012: Fixtures removed, tests split into unit and live

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-12-04 |
| Context | After ADR-011 the app was live-only, but the test suite still depended on scripted `FakeLLM`/`FakeSearch` doubles and a `fixtures/` tree. That kept two parallel realities: the shipped app and the tested one. |
| Decision | Delete `fixtures/` and `tests/fakes.py`. Unit tests keep running with small in-test doubles and plain data (no network). End-to-end tests run against the real `OpenAICompatibleLLM` and the selected live search provider, are marked `@pytest.mark.live`, and are skipped automatically when the live configuration is incomplete. `pytest.ini` no longer disables sockets. |
| Consequences | What is tested end-to-end is the real pipeline, not a transcript. Live tests spend real API quota, so they run on demand. Deterministic coverage remains for pure units (schemas, budget arithmetic, cache, citations, article assembly, report rendering, exports). |


## ADR-013: `meridian.json` as primary configuration, selectable providers

| Field | Content |
|---|---|
| Status | Accepted |
| Date | 2026-12-06 |
| Context | The single-model/single-provider `.env` setup forced one vendor for every stage and required Tavily even for a casual run. Editing configuration by hand is error-prone, and storing keys in a JSON file would be unsafe if the app is ever hosted. |
| Decision | `meridian.json` (schema-validated, edited from `/settings`) owns every non-secret setting: per-stage models with optional per-group endpoints, search provider selection (DuckDuckGo default, SearXNG, Tavily; Brave and Google PSE were later dropped because both require paid console access), pipeline limits, budget, output and integrations. `.env` carries secrets only; the JSON stores environment variable *names*, resolved machine-env → `.env` → undefined. `REASONING_STAGES` is fixed in code. Tavily's depth and result count are configurable (supersedes the P11 constructor-only freeze). The first save snapshots the effective configuration; a malformed file never prevents startup, and `/settings` repairs it. |
| Consequences | Research and writing can use different models and even different providers. DuckDuckGo needs no key but is best-effort, with typed degradation and no silent fallback. Secrets never appear in the JSON, in templates or in traces. Without the file, legacy `.env` behavior applies. |

## Update note

The owner amendments recorded above (no Docker; any-model live) were decided
on 2026-10-22 and are also documented in [llm-integration.md](llm-integration.md)
and [architecture.md](architecture.md).
Decisions ADR-007..010 were made in Phases 3 to 5 (2026-11-27). ADR-011
followed on 2026-11-30, ADR-012 on 2026-12-04, and ADR-013 on 2026-12-06.
