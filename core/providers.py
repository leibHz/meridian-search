"""Provider abstractions — the Abstraction pillar (prompt §2).

`LLMProvider` and `SearchProvider` are `abc.ABC` classes implemented by both
in-test doubles and the real clients
(OpenAICompatibleLLM / TavilySearch, Phase 2). Handlers depend on these
abstractions, never on concrete clients (constructor dependency injection).
Pure contracts: no SDK imports here.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass


@dataclass
class LLMResponse:
    """Normalized LLM answer shared by every `LLMProvider` implementation."""

    content: str
    tool_calls: list[dict] | None
    reasoning_details: list | None
    usage: dict
    finish_reason: str


class LLMProvider(abc.ABC):
    """Chat-completions provider contract (exact prompt §9 signature)."""

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        reasoning: bool = False,
        parallel_tool_calls: bool | None = None,
    ) -> LLMResponse:
        """Send one chat request; return the normalized `LLMResponse`.

        No stage parameter in the API: stages are runtime context (the
        caller knows which stage it is in and passes reasoning/REASONING_
        STAGES policy at the service layer).

        `parallel_tool_calls` is the D-07/§9.3 mode flag (true in parallel
        mode, false in eco) — optional with a provider-default None so the
        Phase-1 four-argument call shape stays byte-compatible; the real
        provider maps it onto the SDK request. It is deliberately NOT part
        of the D-09 cache-key field set (the flag shapes provider-side
        execution, never the response content).
        """
        raise NotImplementedError


class SearchProvider(abc.ABC):
    """Web-search provider contract (Tavily-shaped results)."""

    def search_web(self, query: str, max_results: int = 5) -> list[dict]:
        """Return up to `max_results` results for `query`.

        Result shape mirrors Tavily with image descriptions:
        {"url", "title", "content", "images": [{"url", "description"}]}.
        """
        raise NotImplementedError
