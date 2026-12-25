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
from collections.abc import Mapping

from core.providers import LLMProvider, LLMResponse
from core.repair import strip_think
from core.rules import require_live
from services.budget import (
    ProviderOverloadError,
    ProviderRateLimitError,
    ProviderRequestError,
)
from services.streaming import RunCancelled, StreamScope, current_stream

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
R_PROVIDER_403 = (
    "O provedor recusou a autorização (403). Verifique a chave de API do "
    "endpoint configurado no .env e se ela tem acesso ao modelo escolhido."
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
R_PROVIDER_INCOMPLETE = (
    "O provedor encerrou a resposta em streaming antes do fim. "
    "A execução vai tentar novamente."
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
        403: R_PROVIDER_403,
        404: R_PROVIDER_404,
    }.get(status, R_PROVIDER_UNKNOWN)
    # The provider's own detail is what makes a live failure diagnosable
    # (e.g. an unsupported parameter name). Truncated, control chars removed.
    detail = re.sub(r"[\x00-\x1f\x7f]+", " ", str(error)).strip()
    if detail:
        message = f"{message} Detalhe: {detail[:300]}"
    return ProviderRequestError(message)


def _field(obj: object, name: str, default=None):
    """Read one attribute/key tolerantly (SDK objects, dict doubles, extra)."""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        value = obj.get(name, default)
    else:
        value = getattr(obj, name, default)
        if value is None:
            extra = getattr(obj, "model_extra", None)
            if isinstance(extra, Mapping):
                value = extra.get(name, default)
    return default if value is None else value


def _detail_dict(item: object) -> dict:
    if isinstance(item, Mapping):
        return dict(item)
    if hasattr(item, "model_dump"):
        try:
            dumped = item.model_dump()
            if isinstance(dumped, dict):
                return dumped
        except Exception:  # noqa: BLE001 — best-effort normalization
            pass
    text = getattr(item, "text", None) or getattr(item, "summary", None) or str(item)
    return {"type": "reasoning.text", "text": str(text)}


def _reasoning_from_delta(delta: object) -> tuple[str, list[dict]]:
    """Return (text, details) for one streaming chunk's reasoning fields."""
    details = _field(delta, "reasoning_details")
    normalized: list[dict] = []
    texts: list[str] = []
    if details:
        items = [details] if isinstance(details, (Mapping, str)) else list(details)
        for item in items:
            if isinstance(item, str):
                texts.append(item)
                normalized.append({"type": "reasoning.text", "text": item})
                continue
            entry = _detail_dict(item)
            normalized.append(entry)
            text = entry.get("text") or entry.get("summary") or ""
            if text:
                texts.append(str(text))
        if texts:
            return "".join(texts), normalized
    for key in ("reasoning", "reasoning_content"):
        value = _field(delta, key)
        if isinstance(value, str) and value:
            return value, []
        if isinstance(value, Mapping):
            text = value.get("text") or value.get("summary") or ""
            if text:
                return str(text), [{"type": "reasoning.text", "text": str(text)}]
    return "", normalized


class _ThinkSplitter:
    """Split inline think-tag regions from visible content across deltas."""

    _OPEN_THINK = "<" + "think" + ">"
    _CLOSE_THINK = "</" + "think" + ">"
    _OPENS = (_OPEN_THINK, "[think]", "<wf>")
    _CLOSES = (_CLOSE_THINK, "[/think]", "</wf>")
    _TAGS = tuple((tag, True) for tag in _OPENS) + tuple(
        (tag, False) for tag in _CLOSES
    )

    def __init__(self, on_piece) -> None:
        self._on_piece = on_piece
        self._in_think = False
        self._buffer = ""

    def feed(self, text: str) -> None:
        self._buffer += text
        self._drain(final=False)

    def flush(self) -> None:
        self._drain(final=True)

    def _emit(self, kind: str, text: str) -> None:
        if text:
            self._on_piece(kind, text)

    def _drain(self, *, final: bool) -> None:
        while self._buffer:
            lowered = self._buffer.lower()
            found: tuple[int, str, bool] | None = None
            for tag, opens in self._TAGS:
                index = lowered.find(tag)
                if index == -1:
                    continue
                if found is None or index < found[0] or (
                    index == found[0] and len(tag) > len(found[1])
                ):
                    found = (index, tag, opens)
            if found is not None:
                index, _tag, opens = found
                if index:
                    self._emit("thinking" if self._in_think else "text", self._buffer[:index])
                self._buffer = self._buffer[index + len(_tag):]
                self._in_think = opens
                continue
            if final:
                self._emit("thinking" if self._in_think else "text", self._buffer)
                self._buffer = ""
                return
            keep = 0
            for tag, _opens in self._TAGS:
                for size in range(1, min(len(tag), len(self._buffer)) + 1):
                    if self._buffer[-size:].lower() == tag[:size]:
                        keep = max(keep, size)
            if len(self._buffer) > keep:
                cut = len(self._buffer) - keep
                self._emit(
                    "thinking" if self._in_think else "text",
                    self._buffer[:cut],
                )
                self._buffer = self._buffer[cut:]
            return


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
        scope = current_stream()
        if scope is not None:
            return self._chat_stream(scope, kwargs)
        return self._chat_once(kwargs)

    def _chat_once(self, kwargs: dict) -> LLMResponse:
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

    def _chat_stream(self, scope: StreamScope, kwargs: dict) -> LLMResponse:
        request = dict(kwargs)
        request["stream"] = True
        scope.live("start", {"model": self._model})
        try:
            stream = self._client.chat.completions.create(**request)
        except Exception as error:  # noqa: BLE001 — mapped, never leaked raw
            raise map_provider_error(error) from error

        raw_content: list[str] = []
        field_thinking: list[str] = []
        inline_thinking: list[str] = []
        raw_details: list[dict] = []
        tool_acc: dict[int, dict[str, str]] = {}

        def _on_piece(kind: str, text: str) -> None:
            if kind == "thinking":
                inline_thinking.append(text)
                scope.live("thinking", {"delta": text})
            else:
                scope.live("text", {"delta": text})

        splitter = _ThinkSplitter(_on_piece)
        # None until the provider's terminal chunk carries a finish_reason:
        # a stream that ends without one was truncated mid-response and must
        # not be returned/cached as a complete answer.
        finish_reason: str | None = None
        usage_dict: dict = {}
        try:
            for chunk in stream:
                if scope.cancelled():
                    raise RunCancelled()
                chunk_usage = _field(chunk, "usage")
                if chunk_usage is not None:
                    if hasattr(chunk_usage, "model_dump"):
                        usage_dict = chunk_usage.model_dump() or {}
                    elif isinstance(chunk_usage, Mapping):
                        usage_dict = dict(chunk_usage)
                choices = _field(chunk, "choices", []) or []
                for choice in choices:
                    reason = _field(choice, "finish_reason")
                    if reason:
                        finish_reason = str(reason)
                    delta = _field(choice, "delta")
                    if delta is None:
                        # Some doubles echo the final choice.message instead.
                        delta = _field(choice, "message")
                    if delta is None:
                        continue
                    content = _field(delta, "content")
                    if content:
                        text = str(content)
                        raw_content.append(text)
                        splitter.feed(text)
                    reasoning_delta, details = _reasoning_from_delta(delta)
                    if details:
                        raw_details.extend(details)
                    if reasoning_delta:
                        field_thinking.append(reasoning_delta)
                        scope.live("thinking", {"delta": reasoning_delta})
                    for call in _field(delta, "tool_calls", []) or []:
                        index = int(_field(call, "index", 0) or 0)
                        entry = tool_acc.setdefault(
                            index, {"id": "", "name": "", "arguments": ""}
                        )
                        call_id = _field(call, "id")
                        if call_id:
                            entry["id"] = str(call_id)
                        function = _field(call, "function")
                        name_fragment = _field(function, "name", "") if function is not None else _field(call, "name", "")
                        args_fragment = (
                            _field(function, "arguments", "")
                            if function is not None
                            else _field(call, "arguments", "")
                        )
                        if name_fragment:
                            entry["name"] += str(name_fragment)
                        if args_fragment:
                            entry["arguments"] += str(args_fragment)
                        scope.live(
                            "tool_call",
                            {
                                "index": index,
                                "id": entry["id"],
                                "name_delta": str(name_fragment or ""),
                                "arguments_delta": str(args_fragment or ""),
                            },
                        )
            splitter.flush()
        except RunCancelled:
            raise
        except Exception as error:  # noqa: BLE001 — map provider stream errors
            raise map_provider_error(error) from error
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001 — best-effort close
                    pass

        if finish_reason is None:
            raise ProviderOverloadError(R_PROVIDER_INCOMPLETE)

        tool_calls = None
        if tool_acc:
            tool_calls = [
                {
                    "id": tool_acc[index]["id"],
                    "name": tool_acc[index]["name"],
                    "arguments": tool_acc[index]["arguments"],
                }
                for index in sorted(tool_acc)
                if tool_acc[index]["name"] or tool_acc[index]["id"]
            ] or None
        reasoning_details: list[dict] | None = None
        has_detail_text = any(
            entry.get("text") or entry.get("summary") for entry in raw_details
        )
        if raw_details:
            reasoning_details = list(raw_details)
            if field_thinking and not has_detail_text:
                reasoning_details.append(
                    {"type": "reasoning.text", "text": "".join(field_thinking)}
                )
            if inline_thinking:
                reasoning_details.append(
                    {"type": "reasoning.text", "text": "".join(inline_thinking)}
                )
        elif field_thinking or inline_thinking:
            reasoning_details = [
                {
                    "type": "reasoning.text",
                    "text": "".join(field_thinking + inline_thinking),
                }
            ]
        return LLMResponse(
            content=strip_think("".join(raw_content)),
            tool_calls=tool_calls,
            reasoning_details=reasoning_details,
            usage=usage_dict or {},
            finish_reason=finish_reason,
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
