"""Application settings — the single `Settings` class (pydantic-settings).

Mirrors every prompt §13 variable. The app runs in live mode only: real
environment variables win over the .env file (pydantic-settings default
precedence). `llm_model` and the API keys are deliberately NOT validated
here: the check lives in core/rules.py and runs when a run is created, so
the app can start (and show exactly what is missing) with an empty .env.
"""

import os
from pathlib import Path

from pydantic import ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Reasoning stages are FIXED in code (owner decision 2026-12-06): not a
# .env variable and not a meridian.json field.
REASONING_STAGES = frozenset({"plan", "criteria", "writing"})

# Model groups: research stages default to `research_model`, long-form stages
# to `writing_model`; `stage_models` overrides win over both.
RESEARCH_STAGES = ("scope", "interview", "plan", "round", "review")
WRITING_STAGES = ("write", "polish")

# Per-stage max_tokens, keyed by the LOCKED D-15 stage vocabulary. Configured
# here, never hardcoded inside agents (LLM-06). `verify` and `export` are code
# stages (no LLM call), so they carry no entry. The analysis stages get 8k and
# the long-form stages 16k — context windows are much larger, and this is an
# output ceiling, not an input limit.
STAGE_MAX_TOKENS: dict[str, int] = {
    "scope": 8192,
    "interview": 8192,
    "plan": 8192,
    "round": 8192,
    "review": 8192,
    "write": 16384,
    "polish": 16384,
}


class Settings(BaseSettings):
    """Typed configuration (prompt §13) — live mode only."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # LLM / search (required for every run — see core/rules.py)
    llm_model: str = ""
    llm_base_url: str = ""
    llm_api_key: str = ""
    tavily_api_key: str = ""
    # Variable NAMES each secret was configured under (for honest refusals).
    llm_api_key_env: str = ""
    tavily_api_key_env: str = ""

    # Per-stage models/endpoints (meridian.json; empty = single shared model)
    research_model: str = ""
    writing_model: str = ""
    stage_models: dict[str, str] = {}
    stage_endpoints: dict[str, dict[str, str]] = {}

    # Search provider selection (default: keyless DuckDuckGo)
    search_provider: str = "duckduckgo"
    search_depth: str = "basic"
    search_max_results: int = 5
    searxng_base_url: str = ""

    # Reasoning behavior
    use_tool_calling: bool = True
    max_tool_steps: int = 4
    store_reasoning: bool = False
    show_thinking: bool = True

    # Pipeline limits
    max_rounds: int = 3
    concurrency: int = 3
    hard_timeout: int = 300

    # Budget (0 = per-run limits unset; the daily cap is always on)
    max_llm_calls: int = 0
    max_search_calls: int = 0
    daily_llm_call_limit: int = 45
    requests_per_minute: int = 20

    # Output language
    output_language: str = "pt-BR"
    include_images: bool = True

    # Security / integration
    secret_key: str = ""
    app_token: str = ""
    webhook_url: str = ""

    def model_for(self, stage: str) -> str:
        """Resolve the model for one stage: override → group → shared model."""
        override = self.stage_models.get(stage)
        if override:
            return override
        if stage in RESEARCH_STAGES:
            return self.research_model or self.writing_model or self.llm_model
        if stage in WRITING_STAGES:
            return self.writing_model or self.research_model or self.llm_model
        return self.llm_model or self.research_model or self.writing_model

    def endpoint_for(self, stage: str) -> tuple[str, str]:
        """Resolve `(base_url, api_key)` for one stage.

        Placeholder rows written by the /settings form (`{"base_url": ""}`) are
        not configuration: when no real endpoint row exists, the shared
        endpoint/key still applies. Once any endpoint is configured, the URL
        and key are resolved field-by-field from the stage row, then the group
        row. A configured endpoint NEVER inherits the shared API key — a group
        or stage that names no key (or names an unresolved variable) resolves
        to an empty key so readiness validation can refuse it. The shared base
        URL remains the fallback when an explicit row omits the URL.
        """
        configured = {
            name: entry
            for name, entry in (self.stage_endpoints or {}).items()
            if self._has_endpoint(entry)
        }
        if not configured:
            return self.llm_base_url, self.llm_api_key

        group = "research" if stage in RESEARCH_STAGES else "writing"
        stage_entry = configured.get(stage)
        group_entry = configured.get(group)
        if stage_entry is None and group_entry is None:
            # Endpoints are configured: an unconfigured stage must not silently
            # inherit the shared endpoint/key (readiness reports the gap).
            return "", ""

        base_url = ""
        for entry in (stage_entry, group_entry):
            if entry and entry.get("base_url"):
                base_url = str(entry["base_url"])
                break
        if not base_url:
            base_url = self.llm_base_url

        api_key = ""
        for entry in (stage_entry, group_entry):
            if not entry:
                continue
            if entry.get("api_key_env") or entry.get("api_key"):
                # The first row that declares a key owns it: an unresolved
                # named variable stays empty instead of borrowing another key.
                api_key = str(entry.get("api_key") or "")
                break
        return base_url, api_key

    @staticmethod
    def _has_endpoint(entry: object) -> bool:
        """True when an endpoint row actually carries a value.

        Empty rows written by the settings form (`{"base_url": ""}`) are
        placeholders, not configuration — they must never win over a group or
        disable the shared endpoint.
        """
        if not isinstance(entry, dict):
            return False
        return any(entry.get(key) for key in ("base_url", "api_key_env", "api_key"))

    @field_validator(
        "max_tool_steps", "max_rounds", "concurrency", "hard_timeout", mode="before"
    )
    @classmethod
    def _pipeline_lower_bounds(cls, value: object, info: ValidationInfo) -> object:
        """IN-06: pipeline knobs must be >= 1 (0/negative would disable the loop)."""
        return _checked_int(value, info.field_name or "", minimum=1)

    @field_validator(
        "max_llm_calls",
        "max_search_calls",
        "daily_llm_call_limit",
        "requests_per_minute",
        mode="before",
    )
    @classmethod
    def _budget_lower_bounds(cls, value: object, info: ValidationInfo) -> object:
        """IN-06: budget fields are non-negative; 0 stays the unset sentinel (D-08)."""
        return _checked_int(value, info.field_name or "", minimum=0)


def _checked_int(value: object, field_name: str, *, minimum: int) -> int:
    """Enforce an IN-06 lower bound, fail-loud with the uppercase env-var name.

    pydantic-settings hands env values through mode="before" as raw strings,
    so numeric strings are coerced here; anything else (bools, non-numeric
    text) is rejected with the env-var name embedded so a bad .env line tells
    the owner exactly which knob to fix.
    """
    env_var = field_name.upper()
    rejected = f"{env_var} deve ser um inteiro — valor recebido: {value!r}"
    if isinstance(value, bool):
        raise ValueError(rejected)
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError as error:
            raise ValueError(rejected) from error
    if not isinstance(value, int):
        raise ValueError(rejected)
    if value < minimum:
        raise ValueError(f"{env_var} deve ser >= {minimum} — valor recebido: {value!r}")
    return value


def load_settings(root: Path) -> Settings:
    """Effective settings for `root`: meridian.json first, `.env` for secrets.

    Non-secret values come from `meridian.json` when it exists and is valid;
    legacy `.env` values still apply underneath. Secrets are resolved by
    variable NAME (machine environment → root/.env). A missing or invalid
    JSON file degrades to the legacy `.env`-only behavior — the settings page
    surfaces the file error separately.
    """
    from core.meridian import read_dotenv, resolve_secret
    from services.configfile import load_raw

    root = Path(root)
    dotenv = read_dotenv(root / ".env")
    settings = Settings(_env_file=root / ".env")
    data, error = load_raw(root)
    if error or not data:
        return settings
    # With a valid meridian.json, non-secret fallbacks are CODE DEFAULTS —
    # legacy .env non-secrets do NOT leak through (only secrets may).
    defaults = Settings(_env_file=None)

    def secret(name: object, fallback: str = "") -> str:
        # An explicitly named variable that does not resolve yields EMPTY
        # (readiness must refuse with that name) — never a legacy key.
        if isinstance(name, str) and name:
            return resolve_secret(name, environ=os.environ, dotenv=dotenv) or ""
        return fallback

    llm = data.get("llm", {})
    models = llm.get("models", {})
    search = data.get("search", {})
    pipeline = data.get("pipeline", {})
    budget = data.get("budget", {})
    output = data.get("output", {})
    integrations = data.get("integrations", {})

    endpoints: dict[str, dict[str, str]] = {}
    for stage, entry in llm.get("endpoints", {}).items():
        if not isinstance(entry, dict):
            continue
        # Placeholder rows from the /settings form are not configuration.
        if not entry.get("base_url") and not entry.get("api_key_env"):
            continue
        resolved = {"base_url": entry.get("base_url", "")}
        if entry.get("api_key_env"):
            resolved["api_key_env"] = entry["api_key_env"]
            resolved["api_key"] = secret(entry["api_key_env"])
        endpoints[stage] = resolved

    provider = search.get("provider", defaults.search_provider)
    provider_config = search.get(provider, {})
    if not isinstance(provider_config, dict):
        provider_config = {}
    search_max_results = provider_config.get(
        "max_results", defaults.search_max_results
    )

    update: dict = {
        "llm_base_url": llm.get("base_url", defaults.llm_base_url),
        "llm_api_key": secret(llm.get("api_key_env"), settings.llm_api_key),
        "llm_api_key_env": llm.get("api_key_env", ""),
        "tavily_api_key_env": search.get("tavily", {}).get("api_key_env", ""),
        "llm_model": models.get("research", defaults.llm_model),
        "research_model": models.get("research", defaults.research_model),
        "writing_model": models.get("writing", defaults.writing_model),
        "stage_models": dict(models.get("overrides", {}) or {}),
        "stage_endpoints": endpoints,
        "search_provider": search.get("provider", defaults.search_provider),
        "searxng_base_url": search.get("searxng", {}).get("base_url", defaults.searxng_base_url),
        "tavily_api_key": secret(search.get("tavily", {}).get("api_key_env"), settings.tavily_api_key),
        "search_depth": search.get("tavily", {}).get("depth", defaults.search_depth),
        "search_max_results": search_max_results,
        "app_token": secret(integrations.get("app_token_env"), settings.app_token),
        "webhook_url": integrations.get("webhook_url", defaults.webhook_url),
    }
    for target, source in (
        (("max_rounds", "max_tool_steps", "concurrency", "hard_timeout"), pipeline),
        (
            ("max_llm_calls", "max_search_calls", "daily_llm_call_limit", "requests_per_minute"),
            budget,
        ),
    ):
        for name in target:
            update[name] = source.get(name, getattr(defaults, name))
    update["output_language"] = output.get("language", defaults.output_language)
    for name in ("store_reasoning", "show_thinking", "use_tool_calling", "include_images"):
        update[name] = output.get(name, getattr(defaults, name))
    return settings.model_copy(update=update)
    
