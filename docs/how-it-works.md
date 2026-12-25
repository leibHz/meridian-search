# How it works: the pipeline

From the typed topic to export: the stages from prompt §3, in the mode the user
chooses. The engine is **headless**. It runs from the console
(`python -m app.cli "topic"`), from the Flask interface, and from tests. In
production the responses come from the real LLM and search; unit tests replace
those providers with small in-test doubles, and the end-to-end suite runs the
real ones. The flow is the same in every case.

## 1. Scope

`ScopeAgent` turns the topic into a **briefing** (objective, target audience,
framing). If something essential is ambiguous, it asks **at most 2
clarification questions** with a **"skip"** option. It never blocks the user.

## 2. Perspectives and simulated interviews

**3 perspectives** (technical, historical, practical). Each one conducts a
**simulated interview** between a "writer" and an "expert", **grounded in
searches**: each expert turn is backed by a real search, and the second turn
adds a counterpoint. Default: **2 turns**.

## 3. Hierarchical plan

`PlannerAgent` generates the outline with sections and subsections and, **for
each section**, **sub-questions** and **objective success criteria**. The plan
(with its criteria) is shown **before** research begins, so later progress is
measurable against it.

## 4. Research rounds

In each round, for the still-open sub-questions:

- **generate queries** considering what has already been found;
- **search in parallel** (`parallel` mode, up to `CONCURRENCY=3` concurrent).
  In `eco` mode it runs sequentially (1 call at a time);
- **read the pages** (`read_url`, public URLs only) and **extract only the
  evidence tied to the sub-question**, with a **source id** (`S1`, `S2`, ...)
  assigned by code;
- **ignore** low-quality sources (empty, error pages, duplicates) and
  **already-analyzed URLs** (URL registry);
- **compress the notes** to limit context.

Agent loop with function calls (`search_web`, `read_url`) bounded by
`MAX_TOOL_STEPS=4`; details in [llm-integration.md](llm-integration.md).

### Stop criterion (Reviewer)

At the end of each round, `ReviewerAgent` marks which **success criteria**
were met. It stops when:

- **all** criteria are met; **or**
- `MAX_ROUNDS=3` is reached; **or**
- the research rounds exceed `HARD_TIMEOUT=300 s` in total.

## 5. Writing and polishing

`WriterAgent` writes **section by section**, using only the notes for that
section, each citable claim with `[Sx]` (ids outside the section's notes are
removed in code, with a warning). Then `PolishAgent` polishes in two passes:
**removal of repetitions** and **executive summary at the top**.

## 6. Verification by code (`verify` stage)

It is not the LLM that validates: the `verify` stage runs **code only** (zero
LLM calls) over the assembled article:

- the verifier (`services/citations.py`) guarantees that every `[Sx]` exists
  in the run's source registry; an invalid one is **removed and logged** with
  a pt-BR warning, and the "Referências" [References] section is
  **rebuilt using only URLs that search returned** (never two references
  sections);
- `ImageService` (`services/images.py`) validates the **metadata** of images
  coming from search (description, caption, credit pointing to the origin
  page), discards broken entries with a warning, and persists the normalized
  ones (`url`, `caption`, `credit_url`) in `sources.json`. No byte download
  at this stage; a run **without images** completes normally;
- a trace event records the counts (valid/removed citations, normalized/
  rejected images), so the audit trail stays in the artifact.

## 7. Artifact manifest

Each run writes to `data/runs/<id>/`:

- **`trace.json`**: one event per line (stage, model, calls, estimated
  tokens, time, warning when present), locked stage vocabulary:
  `scope, interview, plan, round, review, write, polish, verify, export`;
- **`sources.json`**: the source registry (stable S1..Sn, registration order,
  image metadata normalized after verify);
- **`plan.json`**: the validated plan (sections, sub-questions, criteria);
- **`article.md`**: the article: title, executive summary, chapters with
  verified `[Sx]`, references;
- **`report.html`**: the self-contained visual report;
- **`report.md`**: Markdown with table of contents and references;
- **`report.docx`**: Word projection (headings, lists, tables, and local
  images, PNG/JPEG, 5 MB limit per image);
- **`report.pdf`**: WeasyPrint over the same HTML with the print stylesheet
  (white background, A4, 20mm/18mm margins, "Página X de Y" [Page X of Y]).
  If Pango is not available on the host, the PDF is absent with a warning and
  printing instructions; HTML/Markdown/DOCX continue to be generated.

## 8. Automatic export (`export` stage)

The `export` stage runs **after** `verify`, inside the run itself, and is the
only place that writes `report.*`:

1. assembles the document with all artifacts marked as available;
2. generates Markdown and DOCX from `article.md`;
3. generates the PDF from the **same** HTML document;
4. rewrites `report.html` last with the real availability flags
   (an artifact that failed appears as "indisponível" [unavailable], never as
   a dead link);
5. logs the status of each export in **one** trace event of the `export`
   stage (artifact name in the `model` field, cause in `warning`).

No export failure brings down the run (D-08/D-10). Visual anatomy in
[report-design.md](report-design.md).

## 9. From browser to report (Phase 4)

- **Home** (`/`): form with topic, style, mode, language, images, and profile;
  LIVE / CONFIGURAÇÃO PENDENTE [PENDING CONFIGURATION] badge always visible in
  text; daily budget; recent runs.
- **Creation** (`POST /runs`): CSRF + validation + rate limit; `JobRunner`
  enqueues a job (1 at a time) and redirects to the run page.
- **Run** (`/runs/<id>`): seven collapsed stages from the pipeline vocabulary,
  live counters (rounds, queries, URLs, calls), and an event log in mono. The
  progress comes from **SSE** at `/runs/<id>/events`, which replays persisted
  events and survives a reload; if the stream drops, the client polls
  `/api/v1/runs/<id>/events`.
- **Cancel** (`POST /runs/<id>/cancel`): triggers the cooperative
  `ctx.cancelled` flag; agents finish the current unit and stop at the
  boundary of the next stage.
- **Report** (`/runs/<id>/report`): serves `report.html` with its own CSP;
  the Export menu points to the sibling artifacts (`report.pdf`, `.docx`,
  `.md`, `.html`).
- **History** (`/history`): search, open, download `.zip`, and delete.
- **Settings** (`/settings`): edits every non-secret setting and writes
  `meridian.json`. The page also shows the daily budget and a local
  authentication button when `APP_TOKEN` is set.
- **Schedules** (`/schedules`): recurring topics; each scheduled run is a live
  research run (spends quota without confirmation, within the daily limit).
  The scheduler reloads persisted schedules on every start.

## Modes and infrastructure

- **`parallel` (default)**: concurrent researchers and extractions, limit
  `CONCURRENCY=3`; `parallel_tool_calls=true`.
- **`eco`**: **one agent at a time**, with sequential searches, extractions, and
  calls (`RateLimiter` honors `REQUESTS_PER_MINUTE=20`). Same result, slower
  and gentler on quotas; `parallel_tool_calls=false`.
- **`live-test` profile**: eco mode, 2 perspectives × 1 turn, 1 round, up to 3
  sections, and 40 calls, the economical preset for the owner's live test
  (RUNT-05).

App infrastructure: **`JobRunner`** (`ThreadPoolExecutor`, 1 job at a time)
writes **stages/events to SQLite** (the `events` table), served by **SSE** at
`/runs/<id>/events`: stage-by-stage progress, live counters, and a
cooperative **Cancel** button; reloading the page does not lose progress. See
the job diagram in [architecture.md](architecture.md).

Resilience: chained JSON repair (strip reasoning blocks, extract the JSON
snippet, last attempt by regex) with a bounded retry; if a stage fails, **best
partial result with a warning**, never a dead screen.
