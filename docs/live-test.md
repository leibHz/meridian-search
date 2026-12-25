# Live test (step by step)

> The app runs **only in live mode**: there is no offline mode and no
> per-run confirmation. Every research run spends LLM and search quota, so the
> `live-test` profile exists to make the first test economical. This document
> is the procedure script.

## Mandatory configuration

1. In `.env`, set `LLM_API_KEY` (and the search provider key if you pick one
   that needs it). Secrets stay in the environment, never in `meridian.json`.
2. In **`/settings`**, set the models (research and writing, or one shared
   model) in `vendor/model` format, the LLM base URL if not OpenRouter, and
   the search provider. The default provider, DuckDuckGo, needs no key; to
   use Tavily, set its key variable and depth there.

If something required is missing, the run is **refused** (fail-closed) with a
message naming the **first** failed condition. Nothing is persisted or
enqueued, and there is no fallback to simulated data. The full configuration
reference is [meridian-json.md](meridian-json.md).

The top badge shows **LIVE** when configuration is complete and
**CONFIGURAÇÃO PENDENTE** [PENDING CONFIGURATION] when something is missing.
The exact reason appears in Settings and in `/api/v1/health`
(`live_ready` / `live_reason`).

## `live-test` profile (RUNT-05)

Select **Live test** in the Home Profile field. It pins the economical limits:

- **eco** mode (sequential, `REQUESTS_PER_MINUTE=20`);
- **2 perspectives**, with **1 interview turn**;
- **1 research round**;
- at most **3 sections**;
- at most **40 LLM calls**.

The profile is covered by the live suite
(`tests/test_app.py::test_live_test_profile_is_honored_end_to_end`), which runs
only when credentials are configured.

## Run it

1. Fill in `.env` as above and start the app (`python wsgi.py`).
2. Check the **LIVE** badge at the top.
3. On Home, choose the **Live test** profile and click **Iniciar pesquisa**
   [Start research].
4. Follow the run on the stages page: scope → interviews → plan → rounds →
   writing → verification → export, with real counters.

## What to watch during the run

- **Stages panel**: real state (nothing simulated); the current stage in
  `--accent`, the failure in `--bad` with the cause on one line.
- **Live counters**: rounds, queries, URLs read, and LLM calls.
- **Budget warnings**: as limits approach, and on reaching the end the
  **best partial result is saved with a warning**. No crash.
- **Provider errors**, mapped to a specific pt-BR message:

| HTTP | UI message |
|---|---|
| 400 | "O provedor recusou a requisição (400). Verifique o modelo e o formato da chamada no .env." / "The provider rejected the request (400). Check the model and the call format in .env." |
| 401 | "A chave da API foi recusada (401). Verifique LLM_API_KEY no .env." / "The API key was rejected (401). Check LLM_API_KEY in .env." |
| 402 | "A cota do provedor acabou (402). Recarregue a conta ou escolha outro modelo no .env." / "The provider quota ran out (402). Top up the account or choose another model in .env." |
| 404 | "O modelo não foi encontrado (404). Verifique LLM_MODEL no .env e use o formato vendor/model." / "The model was not found (404). Check LLM_MODEL in .env and use the vendor/model format." |
| 429 | "O provedor limitou a taxa de chamadas (429). A execução vai aguardar e tentar novamente." / "The provider rate-limited calls (429). The run will wait and try again." |
| 5xx | "O provedor está indisponível (erro 5xx). A execução vai tentar novamente." / "The provider is unavailable (5xx error). The run will try again." |

429/5xx errors go through bounded exponential backoff (3 attempts) before
degrading; 400/401/402/404 are immediate. In all cases the run ends with the
best partial result, `partial_reason` filled in, and artifacts persisted in
`data/runs/<id>/`.

## Live-test artifacts

`trace.json` (with the provider warning when present), `sources.json`,
`notes.json` (the notes accumulated per round, the audit trail for the
section ↔ sub-question matching of the writing stage), `plan.json`,
`article.md`, `report.html`, `report.md`, `report.docx`, and
`report.pdf` (if Pango is available). `trace.json` is the main audit: look for
the event of the stage that failed and the `warning` with the specific
message.

## Stop spending quota

To prevent new runs, empty `LLM_API_KEY` (or `TAVILY_API_KEY`) in `.env` and
restart the app: the badge switches to **CONFIGURAÇÃO PENDENTE** and every
run, including scheduled ones, is refused. History keeps previous runs; the
**Baixar .zip** [Download .zip] button packages all artifacts for auditing.
