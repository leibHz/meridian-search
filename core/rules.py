"""Live configuration check — the single choke point before any provider exists.

Pure layer: no Flask/openai/tavily/app imports — importable by tests,
controllers, JobRunner and create_app alike.

The app has ONE mode: live (real LLM + real web search). There is no offline
fallback, so a missing or malformed setting never degrades silently — it
refuses the run with a specific pt-BR reason instead.

CHECK ORDER MATTERS: the refusal reason names the FIRST failed condition
(it feeds the UI, the API health endpoint and the run's error message):

    1. LLM_MODEL    -> empty, or outside the vendor/model shape
    2. LLM_API_KEY  -> empty
    3. TAVILY_API_KEY -> empty

Refusal reason strings are LOCKED copy — surface them verbatim.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_MODEL_SHAPE_RE = re.compile(r"[^/\s]+/[^/\s]+")

# IN-05 echo sanitation: control characters can never flow (unescaped)
# into the refusal reason echoed to logs/UI sinks.
_ECHO_CONTROL_RE = re.compile("[\x00-\x1f\x7f\u0080-\u009f]")

# Locked refusal reason strings (pt-BR: what is missing + where to fix it).
_R_MODEL_EMPTY = (
    "LLM_MODEL não definido — configure no .env antes de executar no modo live."
)
_MODEL_SHAPE_REASON = "LLM_MODEL deve ter o formato vendor/model — recebido: '{value}'"
_R_LLM_API_KEY = (
    "LLM_API_KEY não definida — configure no .env antes de executar no modo live."
)
_R_TAVILY_API_KEY = (
    "TAVILY_API_KEY não definida — configure no .env antes de executar no modo live."
)
_R_ENV_MISSING = "{env} não definida — configure no .env ou como variável de ambiente."
_R_SEARXNG_URL = "SEARXNG_BASE_URL não definida — configure a URL da instância em /settings."

# Stage vocabulary mirrored locally (core/ never imports app/).
_RESEARCH_STAGES = ("scope", "interview", "plan", "round", "review")
_WRITING_STAGES = ("write", "polish")
_ALL_LLM_STAGES = _RESEARCH_STAGES + _WRITING_STAGES


def _sanitize_echo(value: str) -> str:
    """IN-05: strip non-printable control characters before a received
    value is interpolated into the locked shape refusal — an ANSI-bearing
    model string can never flow into a log/UI sink. The LOCKED refusal
    string itself stays byte-identical (only the echoed value is cleaned).
    """
    return _ECHO_CONTROL_RE.sub("", value or "")


@dataclass(frozen=True)
class LiveDecision:
    """Result of a live-configuration evaluation (immutable)."""

    allowed: bool
    reason: str


class LiveDenied(Exception):
    """Raised by `require_live` when the configuration is incomplete."""

    def __init__(self, decision: LiveDecision) -> None:
        self.decision = decision
        super().__init__(decision.reason)


def evaluate_live(settings: object) -> LiveDecision:
    """Check that everything a live run needs is configured.

    Returns a LiveDecision whose reason names the FIRST missing setting.
    Duck-typed on settings (no app/ import inside core/).
    """
    model_for = getattr(settings, "model_for", None)
    models = (
        [model_for(stage) for stage in _ALL_LLM_STAGES]
        if callable(model_for)
        else [getattr(settings, "llm_model", "")]
    )
    if any(not model for model in models):
        return LiveDecision(False, _R_MODEL_EMPTY)
    for model in models:
        if not _MODEL_SHAPE_RE.fullmatch(model):
            return LiveDecision(False, _MODEL_SHAPE_REASON.format(value=_sanitize_echo(model)))

    # Endpoint overrides name their OWN env var in the refusal. Placeholder
    # rows (`{"base_url": ""}`) from the settings form are not configuration.
    raw_endpoints = getattr(settings, "stage_endpoints", {}) or {}
    endpoints = {
        name: entry
        for name, entry in raw_endpoints.items()
        if isinstance(entry, dict)
        and any(entry.get(key) for key in ("base_url", "api_key_env", "api_key"))
    }
    for entry in endpoints.values():
        if entry.get("api_key_env") and not entry.get("api_key"):
            return LiveDecision(False, _R_ENV_MISSING.format(env=entry["api_key_env"]))
    if endpoints:
        for group, stages in (("research", _RESEARCH_STAGES), ("writing", _WRITING_STAGES)):
            if group not in endpoints and not any(stage in endpoints for stage in stages):
                return LiveDecision(
                    False,
                    f"endpoint do grupo '{group}' não configurado — defina base_url "
                    "e a variável da chave em /settings (não há fallback para a chave compartilhada).",
                )
    llm_env = getattr(settings, "llm_api_key_env", "") or "LLM_API_KEY"
    llm_key_reason = (
        _R_LLM_API_KEY if llm_env == "LLM_API_KEY" else _R_ENV_MISSING.format(env=llm_env)
    )
    endpoint_for = getattr(settings, "endpoint_for", None)
    if callable(endpoint_for):
        for stage in _ALL_LLM_STAGES:
            if not endpoint_for(stage)[1]:
                return LiveDecision(False, llm_key_reason)
    elif not getattr(settings, "llm_api_key", ""):
        return LiveDecision(False, llm_key_reason)

    provider = getattr(settings, "search_provider", "tavily") or "tavily"
    if provider == "duckduckgo":
        return LiveDecision(True, "ok")
    if provider == "tavily":
        if not getattr(settings, "tavily_api_key", ""):
            env = getattr(settings, "tavily_api_key_env", "") or "TAVILY_API_KEY"
            reason = (
                _R_TAVILY_API_KEY if env == "TAVILY_API_KEY" else _R_ENV_MISSING.format(env=env)
            )
            return LiveDecision(False, reason)
        return LiveDecision(True, "ok")
    if provider == "searxng":
        if not getattr(settings, "searxng_base_url", ""):
            return LiveDecision(False, _R_SEARXNG_URL)
        return LiveDecision(True, "ok")
    return LiveDecision(False, f"provedor de busca desconhecido: {_sanitize_echo(provider)}")


def require_live(settings: object) -> LiveDecision:
    """Raise LiveDenied unless the live configuration is complete.

    On success the evaluated LiveDecision is returned so callers reuse it.
    """
    decision = evaluate_live(settings)
    if not decision.allowed:
        raise LiveDenied(decision)
    return decision
