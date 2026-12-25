# `meridian.json`: configuration reference

`meridian.json` is the primary configuration file for Meridian Search. It is
edited from the `/settings` page and lives in the project root. The file is
git-ignored because it is machine-specific.

Secrets never live in this file. A secret field stores the name of an
environment variable; the value is resolved at use time from the machine
environment first, then from `.env`. If neither defines it, the value is
undefined and the run is refused with the variable name in the message.

## Precedence

1. Non-secret settings: `meridian.json` (through `/settings`).
2. Without the file, the legacy `.env` values apply, so an old checkout keeps
   working. `.env.example` now carries secrets only. With a valid JSON file,
   non-secret `.env` values are not inherited; missing keys fall back to code
   defaults.
3. Secrets: machine environment, then `.env`, then undefined.

Every field is optional. An absent key means undefined, and the code applies
its documented default. Validation rejects wrong types and unknown providers,
never missing keys. Unknown keys are preserved on save. The file is validated
against `meridian.schema.json` (draft 2020-12) on load and before every atomic
save. An invalid save leaves the previous file byte-identical.

## Recovery

If the file is malformed, the app still starts in a *configuração inválida*
state. Research runs are refused, and `/settings` explains the problem, offers
`GET /settings/raw` to download the raw file, and `POST /settings/reset` to
delete it and return to defaults.

## Reference

### `llm`

| Field | Meaning | Default |
|---|---|---|
| `base_url` | OpenAI-compatible endpoint | `https://openrouter.ai/api/v1` |
| `api_key_env` | Variable holding the LLM key | `LLM_API_KEY` |
| `models.research` | Model for scope, interview, plan, round, review | shared `LLM_MODEL` |
| `models.writing` | Model for write and polish | shared `LLM_MODEL` |
| `models.overrides.<stage>` | Per-stage model override (wins over groups) | unset |
| `endpoints.research.base_url` / `endpoints.writing.base_url` | Optional alternate endpoint per group | shared endpoint |
| `endpoints.research.api_key_env` / `endpoints.writing.api_key_env` | Key variable for that endpoint | shared key |
| `endpoints.<stage>.base_url` / `endpoints.<stage>.api_key_env` | Per-stage endpoint override (wins over the group) | group endpoint |

A single defined model serves every stage. There is no shared-key fallback
between endpoints: once `endpoints` is configured, every group or stage must
define its own `base_url` and `api_key_env`, and readiness refuses an
unconfigured group by name. The legacy single-endpoint behavior applies only
when no `endpoints` block exists. `.env.example` lists suggested variable names
for OpenRouter, OpenAI, Groq, Gemini, Anthropic, Mistral, DeepSeek, Together,
xAI, Cerebras, and NVIDIA NIM (`https://integrate.api.nvidia.com/v1`). Any
OpenAI-compatible Chat Completions endpoint works, including local servers
such as Ollama and LM Studio.

### `search`

One active provider, selected with `provider`. There is no automatic fallback.

| Provider | Fields | Notes |
|---|---|---|
| `duckduckgo` (default) | `max_results` | Keyless and best effort. The ddgs backends rotate (`duckduckgo`, `bing`, `brave`) when one is blocked; ad and redirect links are discarded as sources. Failures degrade with a pt-BR warning, never to another provider. |
| `searxng` | `base_url` | Your instance's JSON API (`/search?q=...&format=json`). Loopback allowed. |
| `tavily` | `api_key_env`, `depth` (`basic`/`advanced`), `max_results` | Depth and result count are configurable here. |

SearXNG setup without Docker is in [searxng.md](searxng.md).

### `pipeline`

`max_rounds` (3), `max_tool_steps` (4), `concurrency` (3), and
`hard_timeout` (300 s). All integers must be at least 1.

### `budget`

`max_llm_calls` (0 means unset), `max_search_calls` (0 means unset),
`daily_llm_call_limit` (45), and `requests_per_minute` (20, eco mode).

### `output`

`language` (`pt-BR`), `use_tool_calling` (true), `store_reasoning` (false), and
`include_images` (true, the default for new runs; the home form can override it
per run). Reasoning stages are fixed in code (`REASONING_STAGES` in
`app/config.py`), not configurable.

### `integrations`

- `app_token_env` (`APP_TOKEN`): the variable that holds the optional route
  token. The value is resolved from the environment or `.env`.
- `webhook_url`: the completion webhook. Edit it at `/settings`; the
  **Testar webhook** button sends a payload without saving the form. When no
  valid `meridian.json` exists, the legacy `WEBHOOK_URL` from `.env` is still
  honored. The payload and delivery rules are in
  [api.md](api.md#webhook-optional).

## Example

```json
{
  "$schema": "./meridian.schema.json",
  "llm": {
    "base_url": "https://openrouter.ai/api/v1",
    "api_key_env": "LLM_API_KEY",
    "models": { "research": "vendor/strong-model", "writing": "vendor/cheap-model" }
  },
  "search": {
    "provider": "duckduckgo",
    "duckduckgo": { "max_results": 5 }
  },
  "budget": { "daily_llm_call_limit": 45 }
}
```

## Hosting guidance

Keep keys in the environment of the host, or in a `.env` that is never
committed. `meridian.json` contains only variable names, so it is safe to copy
between machines; each machine resolves its own keys. Protect write routes with
`APP_TOKEN` when the app is not on loopback.
