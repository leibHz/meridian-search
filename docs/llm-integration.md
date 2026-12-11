# LLM integration

**OpenAI Chat Completions** pattern, the only supported format (maximum
compatibility with providers and compatible local servers; prompt §9).
Endpoints and models are configured at `/settings`; keys come from environment
variables named in `meridian.json` (resolved from the machine environment or
`.env`). OpenRouter details, quotas, and retry are in
[cost-control.md](cost-control.md).

## `LLMProvider` interface

```python
chat(messages, tools=None, tool_choice=None, reasoning=False) -> LLMResponse
```

Normalized `LLMResponse` with `content`, `tool_calls`, `reasoning_details`,
`usage`, `finish_reason`. Test doubles and real providers implement the same
abstract class (`core/providers.py`), polymorphism by constructor injection.

## Models per stage (meridian.json)

`Settings.model_for(stage)` resolves override → research/writing group →
shared model; `Settings.endpoint_for(stage)` resolves the endpoint and key
(with optional per-group overrides). `build_live_llm(settings, stage=...)`
consumes both, and the cache/budget chain keys on the resolved per-stage
model. Reasoning stages are the fixed `REASONING_STAGES` constant in
`app/config.py`, not a setting.

## Reasoning

- Enabled per stage with `extra_body={"reasoning": {"enabled": True}}` **only
  for OpenRouter endpoints**. Other OpenAI-compatible providers (e.g. NVIDIA
  NIM) reject the parameter with a 400, so `build_live_llm` marks their
  `reasoning_style="none"` and the flag is not sent. **Which stages
  enable reasoning is controlled by `REASONING_STAGES`.** The locked keys are **plan**,
  **criteria**, and **writing**; pipeline stages decode by **explicit
  alias** (`app/agents/base.py`): `plan→plan`, `review→criteria`,
  `write→writing` (enabled when the corresponding key is in the set);
  `scope`, `interview`, `round`, and `polish` stay **off**
  (extraction, compression, and interviews, which saves tokens and quota).
- **Multiple turns** (interviews, agent loop): the assistant message keeps
  `reasoning_details`, and the field is **returned intact** in the next call
  (verbatim flow, covered by the unit tests).
- In the SDK, `reasoning_details` may not be a typed attribute: read
  `getattr(message, "reasoning_details", None)` or `message.model_extra`;
  empty is equivalent to omitting the field.
- **Reasoning blocks inside `content`** are **removed by normalization
  before interpreting** the response. The visible text is only what
  remains. The tag set is a **recorded multivariate decision**
  (`core/repair.py`, single source of the rule): the prompt's canonical tag
  (`think`) **and** the legacy training tag (`<wf>`) are covered, and an
  **open block without a closing tag** is removed to the end of the string
  (truncation never leaks the reasoning tail). The test double and the real
  provider (`services/live.py`) use the same helper, so reasoning never reaches
  the interface; by default it is not persisted (`STORE_REASONING=false`).
- **JSON repair**: every structured payload goes through the ladder in
  `core/repair.py`: remove think, extract the snippet (``` fence first,
  then the first balanced object/array), then removal-only cleanup, with at most 3
  attempts; the unrecoverable case degrades to the **best partial result with
  a pt-BR warning** (never invents a field, never crashes).

## Function calling

Standard open format: `tools` with JSON Schema per tool, generated
automatically from the Pydantic schemas (`emit_plan`, `emit_notes`,
`emit_review`). The loop is the generic machinery in `BaseAgent.run_emit_loop`
(`app/agents/base.py`), consumed by the researcher (rounds) and the reviewer:

1. Send `messages` and `tools` in the official shape. The tool format is
   the Chat Completions one: each item is an object `{"type": "function",
   "function": {"name", "description", "parameters"}}`.
2. If the response returns `tool_calls` (finish_reason `tool_calls`),
   **append the assistant message exactly as it came** (with `tool_calls` and
   `reasoning_details`), execute the tools locally, and return a message
   `{"role": "tool", "tool_call_id": <id>, "content": <JSON as text>}` per
   call.
3. Call the model again. **Send `tools` on every request in the loop**; the
   router validates the schema on each call.
4. Stop when the response comes without `tool_calls` (natural end; the
   content still goes through textual JSON extraction) or upon reaching
   `MAX_TOOL_STEPS=4`; at the limit, a **final call with `tool_choice="none"`**
   (tools still sent) with the limit warning recorded in `trace.json`.

Project rules (as implemented):

- `tool_choice`: `"auto"` during exploration; **forced function** on the last
  budget step for **structured outputs**, in the format:
  `{"type": "function", "function": {"name": "..."}}`; `"none"` ends the
  loop.
- `parallel_tool_calls`: `true` in parallel mode, `false` in eco mode. The flag
  travels on every request in the loop (outside the cache-key field set).
- Tools: `search_web(query, max_results)`, `read_url(url)` (`read_url` runs
  the SSRF gate and returns the text **fenced as data**), plus the `emit_*`
  tools.
- Invalid argument or nonexistent tool → a `tool` message with a clear error
  so the model can correct itself; **at most 2 error responses** (errors
  beyond that are counted without a response); it never breaks the loop.
  Only the step budget or a valid emit terminates.
- **Contingency**: `USE_TOOL_CALLING=false` → every structured output becomes
  **JSON as text** extracted by the repair ladder, with the record
  `USE_TOOL_CALLING=false: extração por JSON textual via escada de reparo`
  [extraction via textual JSON through the repair ladder] in `trace.json`
  (one record per stage, not per request).

## Conservative `max_tokens` per stage

Map in `app/config.py` (`STAGE_MAX_TOKENS`, keyed by the locked stage
vocabulary, never hardcoded inside the agents; `verify`/`export` are code
stages, with no LLM call):

| Stage | max_tokens |
|---|---|
| scope | 1500 |
| interview | 1800 |
| plan | 2500 |
| round | 2000 |
| review | 2000 |
| write | 3500 |
| polish | 2500 |

Reasoning consumes the same budget. That is why the values stay in the
conservative range from prompt §9.4 (1,500 to 4,000) and are never blank.

## The live model rule

The original lock in prompt §0.5 (model `minimax/minimax-m3.1-flash:free` as
the only one allowed through OpenRouter) is **superseded** by the owner's
2026-10-22 amendment: live accepts **any model**, as long as `LLM_MODEL` is
non-empty with the shape **`vendor/model`** (two parts separated by a single
slash). Validation runs in `core/rules.py` at live time; execution safety
comes from the error message with context (the 400/401/402/404/429/5xx error
family mapped to pt-BR text in the UI), not from the model list. Audit log
of the change in [decisions.md](decisions.md) ADR-004.

## Native JSON (not a configuration knob)

There is no `USE_JSON_MODE` setting. Without function calling, the pipeline
asks for JSON in the prompt, then extracts and validates it
(`core/repair.py`). If native JSON mode is ever adopted for a provider, it
will be enabled in code: on by default, with no user-facing toggle. Out of
scope: video input.

## Live provider (implemented in `services/live.py`)

`OpenAICompatibleLLM` implements `LLMProvider` over the `openai` SDK:

- constructed **only** inside `build_live_llm`, after `require_live` grants
  (the SDK is imported only on that path);
- `chat()` assembles `model/messages/tools/tool_choice/extra_body/parallel_tool_calls`,
  normalizes `content` (think strip), `tool_calls` (flat shape
  `id/name/arguments`), `reasoning_details` (attribute or `model_extra`),
  `usage`, and `finish_reason`;
- SDK errors are mapped by the taxonomy: **429/5xx** → retryable errors (the
  chain's `ProviderBackoff` makes up to 10 retries after the first call, with
  +10 s linear waits); **400/401/402/404** → `ProviderRequestError` with the
  specific pt-BR message (what happened + what to do).

`PipelineRunner` always assembles the real providers in the constructor. If
the model or the credentials required by the selected endpoint and search
provider are missing, it raises `LiveDenied` with the specific reason. There
is no offline mode and no fallback to simulated data. `JobRunner.submit`
refuses the run with that message (UI and API) before persisting anything.
Unit tests replace the providers through the constructor's
`llm_factory`/`search_provider` parameters; the end-to-end suite uses the
real ones.

`build_live_search` follows the same pattern for Tavily (already present
since Phase 2) and records the provider name in the `model` of the trace
event.
