# Cost control

The product has **explicit cost control**. It is not a hidden optimization;
it is part of the contract. Since the app runs only in live mode, every
research run spends LLM and search quota (Tavily when selected): these limits
are the only protection, including for scheduled runs, which execute with
nobody around.

## Budget limits

| Variable | Semantics | Default |
|---|---|---|
| `MAX_LLM_CALLS` | Maximum LLM calls **per run** (0 = no per-run limit; the daily limit still applies) | 0 |
| `MAX_SEARCH_CALLS` | Maximum searches **per run** (0 = no per-run limit; the daily limit still applies) | 0 |
| `DAILY_LLM_CALL_LIMIT` | Maximum LLM calls **per day** (all runs combined) | 45 |
| `REQUESTS_PER_MINUTE` | Maximum request rate in eco mode | 20 |

These limits are edited in `/settings` (stored in `meridian.json`, group
`budget`). Legacy `.env` names still apply when no JSON file exists.

**`BudgetGuard`** consolidates the counters (implemented in Phase 2,
`services/budget.py`). The guard chain composes over the provider:
**cache → `RateLimiter` → `BudgetGuard.slot()` → backoff → provider**.
`slot()` charges **on call entry** (errors/429 also consume, as in real
life); the daily limit is **always on**. The **Home interface shows the
remaining daily budget** before starting.

## Behavior when exceeded

**On reaching the limit, the run ends with the best partial result and a
visible warning. It never breaks.** The warning states what happened and
what to do (design contract voice §12), and the run saves everything it
managed to produce (partial `article.md`, sources, plan, trace) in
`data/runs/<id>/`.

## `live-test` profile (RUNT-05)

The **Live test** profile on Home constrains the first contact with the
provider: **eco** mode, **2 perspectives × 1 turn**, **1 round**, at most
**3 sections**, and **40 LLM calls**. The limit of 40 is applied per copy of
`Settings` (`services/profiles.py`), without changing the `.env` contract.
The profile is covered by the live end-to-end suite.

## Economy mode (eco)

In **eco** mode, each stage runs **sequentially**: one search, one extraction,
one LLM call at a time, with `RateLimiter` honoring
`REQUESTS_PER_MINUTE=20` (minimum interval between calls, injectable clock
in `services/budget.py`). Same final result, slower and gentler on quotas. In
**parallel** mode, it ramps up to `CONCURRENCY=3` concurrent operations with
the limiter idle.

## Cache

Searches and LLM responses are **cached in SQLite by canonical request hash**
(model, stage, messages, `tool_choice`, reasoning flag, SHA-256; search
includes depth in the key): two runs with the same query spend only one.
**A cache hit does not consume budget** (that is the point of the cache);
cache never persists error or empty responses (avoiding retaining failures
as results), and the write happens only **after payload validation**. The
agent layer confirms or discards the pending row (D-09 purity).

## Model responses

**Conservative `max_tokens` per stage** (1,500 to 4,000; exact map in
[llm-integration.md](llm-integration.md)). Even with giant-context models,
each stage asks for what it needs, nothing more. Reasoning is **off by
default** in the extraction/compression/interview stages (real token
savings). See [llm-integration.md](llm-integration.md).

## OpenRouter: free-plan quota

Exact numbers (daily limit, per-minute limit of `:free` models, effect of
buying credits) **rotate frequently**: **always check the current values in
the OpenRouter limits documentation** (https://openrouter.ai/docs/limits).
**Do not trust hardcoded numbers here**; this doc deliberately does not fix
values.

What protects the run in every mode (LLM-06):

- **Any provider error → bounded retry**, honoring `DAILY_LLM_CALL_LIMIT`.
  It makes **at most 10 retries after the first call**, with +10 s linear
  waits (10 s, 20 s, ... 100 s), on any provider error (owner rule for
  free-tier endpoints), then degrades with a typed message. Each chained call
  charges one budget slot regardless of retries. It never retries forever:
  once backoff is exhausted, the run degrades to the best partial result with
  a warning (never a crash).
- model refusal/provider error arrives with a **clear pt-BR message**
  (400/401/402/404/429/5xx family mapped; see
  [llm-integration.md](llm-integration.md)), with no magic number and no
  hammering the API;
- `DAILY_LLM_CALL_LIMIT=45` closes the front for live tests with margin;
- live Tavily searches also honor `MAX_SEARCH_CALLS`.

## Traceability

Every run writes `trace.json` (stage, model, calls, estimated tokens, time per
stage) in `data/runs/<id>/` for per-run cost auditing.
