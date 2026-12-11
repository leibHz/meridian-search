"""Live providers — OpenAI-compatible chat + Tavily search (Phase 5, LLM-08).

Construction is fail-closed: both builders call `require_live` FIRST and only
then import/construct the SDK client, so an incomplete configuration never
reaches a network client (it raises `LiveDenied` with a pt-BR reason).

Error taxonomy (RUNT-04): the provider's HTTP status is mapped onto the typed
provider-error family — 429/5xx are retryable (the plan-01 backoff handles
them), while 400/401/402/404 are non-retryable `ProviderRequestError` with a
specific pt-BR message naming the failed condition and what the owner should
do. The pipeline records that message as the run's partial reason and still
exports the best partial result.
"""

from __future__ import annotations

import re

from core.providers import LLMProvider, LLMResponse
from core.repair import strip_think
from core.rules import require_live
from services.budget import (
    ProviderOverloadError,
    ProviderRateLimitError,
    ProviderRequestError,
)

# Locked pt-BR provider-error copy (what happened + what to do).
R_PROVIDER_400 = (
    "O provedor recusou a requisição (400). Verifique o modelo e o formato "
    "da chamada no .env."
)
R_PROVIDER_401 = (
    "A chave da API foi recusada (401). Verifique LLM_API_KEY no .env."
)
R_PROVIDER_402 = (
    "A cota do provedor acabou (402). Recarregue a conta ou escolha outro "
    "modelo no .env."
)
R_PROVIDER_404 = (
    "O modelo não foi encontrado (404). Verifique LLM_MODEL no .env e use o "
    "formato vendor/model."
)
R_PROVIDER_429 = (
    "O provedor limitou a taxa de chamadas (429). A execução vai aguardar e "
    "tentar novamente."
)
R_PROVIDER_5XX = (
    "O provedor está indisponível (erro 5xx). A execução vai tentar novamente."
)
R_PROVIDER_UNKNOWN = (
    "O provedor falhou sem um código conhecido. Verifique a conexão e o .env."
)


def _status_of(error: BaseException) -> int | None:
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(error, "response", None)
    code = getattr(response, "status_code", None)
    return code if isinstance(code, int) else None


def map_provider_error(error: BaseException) -> Exception:
    """Map an SDK exception onto the typed provider-error taxonomy."""
    status = _status_of(error)
    if status == 429:
        return ProviderRateLimitError(R_PROVIDER_429)
    if status is not None and 500 <= status < 600:
        return ProviderOverloadError(R_PROVIDER_5XX)
    message = {
        400: R_PROVIDER_400,
        401: R_PROVIDER_401,
        402: R_PROVIDER_402,
        404: R_PROVIDER_404,
    }.get(status, R_PROVIDER_UNKNOWN)
    # The provider's own detail is what makes a live failure diagnosable
    # (e.g. an unsupported parameter name). Truncated, control chars removed.
    detail = re.sub(r"[\x00-\x1f\x7f]+", " ", str(error)).strip()
    if detail:
        message = f"{message} Detalhe: {detail[:300]}"
    return ProviderRequestError(message)


class OpenAICompatibleLLM(LLMProvider):
    """Chat-Completions provider over any OpenAI-compatible endpoint."""

    def __init__(
        self,
        client,
        model: str,
        max_tokens: int | None = None,
        reasoning_style: str = "openrouter",
    ) -> None:
        self._client = client
        self._model = model
        self._max_tokens = max_tokens
        # Only OpenRouter documents the `reasoning` extra_body parameter;
        # other OpenAI-compatible endpoints (e.g. NVIDIA NIM) reject it.
        self._reasoning_style = reasoning_style

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        reasoning: bool = False,
        parallel_tool_calls: bool | None = None,
    ) -> LLMResponse:
        """One normalized chat call; provider errors map to the taxonomy."""
        kwargs: dict = {"model": self._model, "messages": messages}
        if self._max_tokens:
            kwargs["max_tokens"] = self._max_tokens
        if tools:
            kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        if reasoning and self._reasoning_style == "openrouter":
            kwargs["extra_body"] = {"reasoning": {"enabled": True}}
        if parallel_tool_calls is not None:
            kwargs["parallel_tool_calls"] = parallel_tool_calls
        try:
            response = self._client.chat.completions.create(**kwargs)
        except Exception as error:  # noqa: BLE001 — mapped, never leaked raw
            raise map_provider_error(error) from error

        choice = response.choices[0]
        message = choice.message
        raw_reasoning = getattr(message, "reasoning_details", None)
        if not raw_reasoning:
            extra = getattr(message, "model_extra", None) or {}
            raw_reasoning = extra.get("reasoning_details")
        tool_calls = None
        if getattr(message, "tool_calls", None):
            tool_calls = [
                {
                    "id": getattr(call, "id", ""),
                    "name": getattr(getattr(call, "function", None), "name", ""),
                    "arguments": getattr(getattr(call, "function", None), "arguments", ""),
                }
                for call in message.tool_calls
            ]
        usage = getattr(response, "usage", None)
        usage_dict = usage.model_dump() if hasattr(usage, "model_dump") else {}
        return LLMResponse(
            content=strip_think(getattr(message, "content", "") or ""),
            tool_calls=tool_calls,
            reasoning_details=raw_reasoning or None,
            usage=usage_dict or {},
            finish_reason=getattr(choice, "finish_reason", None) or "stop",
        )


def build_live_llm(
    settings,
    max_tokens: int | None = None,
    *,
    stage: str | None = None,
) -> OpenAICompatibleLLM:
    """Construct the live LLM provider — ONLY after `require_live` grants.

    With `stage`, the model and endpoint resolve through the per-stage rules
    (`Settings.model_for` / `endpoint_for`); without it, the shared model and
    endpoint are used (legacy callers).
    """
    require_live(settings)
    from openai import OpenAI  # noqa: PLC0415 — lazy, granted path only

    if stage is not None and hasattr(settings, "endpoint_for"):
        base_url, api_key = settings.endpoint_for(stage)
    else:
        base_url = getattr(settings, "llm_base_url", "")
        api_key = getattr(settings, "llm_api_key", "")
    if stage is not None and hasattr(settings, "model_for"):
        model = settings.model_for(stage)
    else:
        model = getattr(settings, "llm_model", "")

    client = OpenAI(
        base_url=base_url or "https://openrouter.ai/api/v1",
        api_key=api_key,
        # The project's own backoff owns retries; SDK auto-retries would
        # bypass the rate limiter and double-charge the quota. The 300 s
        # timeout accommodates reasoning models with long first tokens.
        timeout=300,
        max_retries=0,
        default_headers={
            "HTTP-Referer": "https://github.com/meridian-search",
            "X-Title": "Meridian Search",
        },
    )
    reasoning_style = "openrouter" if "openrouter.ai" in (base_url or "") else "none"
    return OpenAICompatibleLLM(
        client, str(model), max_tokens=max_tokens, reasoning_style=reasoning_style
    )
