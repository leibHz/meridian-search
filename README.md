# Meridian Search

![Meridian Search report](docs/screenshots/06-report-top.png)

**English** · [Português (BR)](README.pt-BR.md)

A local web app for multi-agent deep research. You type a topic, and it returns
a self-contained HTML report where every `[S1]`-style citation has been checked
by code against the source registry. The run also exports to PDF, DOCX,
Markdown, and HTML.

It runs in live mode only. Every run uses a real LLM (any OpenAI-compatible
API, for example OpenRouter) and real web search (DuckDuckGo by default, with
Tavily or a self-hosted SearXNG instance as options). There is no offline or
mock mode in the app. Unit tests use small in-test doubles, and the end-to-end
suite runs against the real providers and is skipped when credentials are
missing.

## How it works

```mermaid
flowchart LR
    T[Topic] --> SCO[Scope<br/>2 questions max]
    SCO --> INT[3 perspectives +<br/>simulated interviews]
    INT --> PLN[Hierarchical plan +<br/>success criteria]
    PLN --> RND[Research round<br/>search, read, extract]
    RND --> RVW{Reviewer:<br/>criteria met?}
    RVW -- no, rounds left --> RND
    RVW -- yes or limit --> WRT[Write section by section<br/>with citations]
    WRT --> PLH[Polish]
    PLH --> VER[Verify by code<br/>citations and images]
    VER --> EXP[Export<br/>HTML, MD, DOCX, PDF]
```

- Scope turns the topic into a briefing and asks at most two clarifying
  questions, which you can skip.
- Perspectives and interviews produce three perspectives, each with a
  simulated writer/expert interview grounded in real searches.
- Plan is a hierarchical outline with explicit success criteria.
- Research rounds search, read, and extract evidence. A reviewer decides
  deterministically whether the criteria are met, up to `MAX_ROUNDS`.
- Writing goes section by section and cites sources as `[Sx]`.
- Verify and export are plain code with no LLM call. Invalid citations are
  removed, references are rebuilt only from URLs the search actually returned,
  and each export format is attempted independently so one failure never kills
  a run.

The model never decides whether a citation is valid. Code does.

## Features

- Self-contained report with a design-token stylesheet, linked citations, a
  table of contents, a stats bar, and three styles: `blog`, `technical`, and
  `executive`.
- Exports to `report.html`, `report.md`, `report.docx`, and `report.pdf`.
  WeasyPrint produces the PDF; if its system libraries are missing, the run
  degrades to print instructions instead of failing.
- Local Flask app with a home form, live step-by-step progress over SSE (with a
  polling fallback), cooperative cancel, history with search, zip, and delete,
  an editable settings page, and recurring schedules.
- Cost control with daily and per-run call limits, an `eco` sequential mode,
  backoff on 429/5xx, and partial results with a clear warning when a run is
  cut short.
- Security with per-session CSRF, an optional `APP_TOKEN` for writes and the
  API, security headers, a dedicated CSP for the report, path confinement, and
  input and rate limits on run creation.
- Headless use through a CLI and a small JSON API (`/api/v1`) that share the
  same pipeline as the UI.

## Tech stack

Python 3.12+ (local venv on 3.14.4) · Flask · Waitress · Pydantic /
pydantic-settings · SQLite · OpenAI-compatible SDK · Tavily · APScheduler ·
Markdown + nh3 (sanitizing) · WeasyPrint · python-docx · pytest
(+ pytest-socket, pytest-cov)

No agent framework. Orchestration is hand-written in `app/pipeline.py` and
`app/agents/`.

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # then fill in LLM_API_KEY and any provider keys
python wsgi.py
```

Open <http://127.0.0.1:5000>.

`.env` holds secrets only: API keys, `SECRET_KEY`, and the optional
`APP_TOKEN`. Everything else is configured in the browser at `/settings`,
which writes `meridian.json`:

- Models per stage: a stronger model for research, a cheaper one for writing,
  with optional per-stage overrides and alternate endpoints.
- Search provider: DuckDuckGo (default, no key), SearXNG, or Tavily.
- Pipeline limits, budget, output language, and integrations.

Secrets are stored as environment variable names; values resolve from the
machine environment or `.env`. See
[the configuration reference](docs/meridian-json.md). If anything required is
missing, the header badge shows **CONFIGURAÇÃO PENDENTE** [PENDING
CONFIGURATION] and a run is refused with a message that says exactly what is
missing.

If `APP_TOKEN` is set, authenticate the browser once with `?token=<value>` or
with the **Autenticar este navegador** button on `/settings`. The session then
remembers the token.

Every run spends real API quota. The limits that protect you are edited in
`/settings`: the daily LLM call limit (default 45), per-run LLM and search
caps, and the `live-test` profile (eco mode, 2 perspectives, 1 round,
3 sections, 40 calls) for a cheap first run. Scheduled runs are live runs too.

For local debugging, `tools/start_local.ps1` starts the app and the webhook
receiver together and writes separate logs to `logs/app/` and `logs/webhook/`.
See [docs/setup.md](docs/setup.md).

### CLI

```bash
python -m app.cli "residential solar energy in Brazil" --style blog --mode parallel
```

Uses the same configuration (`meridian.json` and `.env`). An incomplete
configuration exits with code 2.

### Tests

```bash
python -m pytest
```

Unit tests run without keys. End-to-end tests are marked `live` and run only
when the live configuration is complete; otherwise pytest skips them with the
same reason the app would refuse a run. Live tests spend real API quota.

## Project layout

```
app/        Flask app: views, templates, agents, pipeline, jobs, models
core/       Pure layer: provider interfaces, config check, trace, JSON repair
services/   Search, page reading, budget, cache, report, exports, citations
tests/      Test suite (unit doubles and live end-to-end)
docs/       Architecture, API, security, configuration, setup
tools/      Local webhook receiver and start/stop scripts
logs/       Local app and webhook logs (git-ignored)
```

## Design notes

- `core/` is a root package with no Flask, `openai`, or `tavily` imports, so
  tests, controllers, and the job runner can all use it without cycles.
- `PipelineRunner` depends on the `LLMProvider` and `SearchProvider`
  abstractions and gets live clients by default. Tests can inject their own
  through the constructor seams.
- A missing or malformed configuration fails closed: nothing is queued and
  there is no silent fallback to fake data.
- One job at a time in a single process, by design.

## Documentation

The detailed docs are in English:

[Index](docs/README.md) · [Architecture](docs/architecture.md) ·
[How the pipeline works](docs/how-it-works.md) ·
[LLM integration](docs/llm-integration.md) · [Cost control](docs/cost-control.md) ·
[Report design](docs/report-design.md) · [API](docs/api.md) ·
[Security](docs/security.md) · [Setup](docs/setup.md) ·
[Configuration](docs/meridian-json.md) · [SearXNG](docs/searxng.md) ·
[Live test](docs/live-test.md) ·
[Credits and inspirations](docs/inspirations.md)

## Screenshots

![Home](docs/screenshots/01-home.png)
![Settings](docs/screenshots/02-settings.png)
![Report: top](docs/screenshots/06-report-top.png)
![Report: statistics](docs/screenshots/07-report-stats.png)
![Report: table](docs/screenshots/08-report-table.png)
![Report: chart](docs/screenshots/09-report-chart.png)
![Report: references](docs/screenshots/10-report-refs.png)

## Inspirations

Conceptual inspirations (STORM and gpt-researcher) are credited in
[docs/inspirations.md](docs/inspirations.md). No third-party code was copied.

## Notice regarding the use of AI

AI agents were used in the project documentation and code comments. 
