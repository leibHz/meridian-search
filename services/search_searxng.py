"""SearXNG search provider — user-hosted metasearch instance (meridian.json).

The instance base URL is user configuration, so loopback/private instances are
allowed (unlike the untrusted page reader in services/reading.py). The JSON
API (`GET /search?q=...&format=json`) is fetched with stdlib urllib and a 15 s
timeout; failures map to the typed provider taxonomy, never to a fallback.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from collections.abc import Callable

from services.budget import ProviderRateLimitError, ProviderRequestError


class SearxngSearch:
    """`SearchProvider` over a SearXNG instance's JSON API."""

    def __init__(self, base_url: str, *, fetcher: Callable[[str], dict] | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._fetcher = fetcher or self._default_fetcher
        self.cache_namespace = f"searxng:{self._base_url}"

    @staticmethod
    def _default_fetcher(url: str) -> dict:
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
            return json.loads(response.read().decode("utf-8"))

    def search_web(self, query: str, max_results: int = 5) -> list[dict]:
        params = urllib.parse.urlencode({"q": query, "format": "json"})
        url = f"{self._base_url}/search?{params}"
        try:
            payload = self._fetcher(url)
        except Exception as error:
            message = str(error).lower()
            if "429" in message or "rate limit" in message:
                raise ProviderRateLimitError(
                    "A instância SearXNG limitou as requisições. Aguarde ou ajuste a instância em /settings."
                ) from error
            raise ProviderRequestError(
                f"A busca SearXNG falhou ({type(error).__name__}). "
                "Verifique a URL da instância em /settings."
            ) from error
        entries = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            raise ProviderRequestError(
                "A instância SearXNG não respondeu no formato esperado (JSON com 'results')."
            )
        results = []
        for entry in entries[:max_results]:
            if not isinstance(entry, dict) or not entry.get("url"):
                continue
            results.append(
                {
                    "url": entry["url"],
                    "title": entry.get("title", ""),
                    "content": entry.get("content") or entry.get("snippet") or "",
                }
            )
        return results
