"""DuckDuckGo search provider — the keyless default (meridian.json).

Best-effort by design: DuckDuckGo has no official search API, so rate limits
and transport failures surface as the typed provider errors (the pipeline
degrades with its pt-BR warning). There is NO silent fallback to another
provider — the user picks the provider in /settings.
"""

from __future__ import annotations

from services.budget import ProviderRateLimitError, ProviderRequestError


class DuckDuckGoSearch:
    """`SearchProvider` over `ddgs`, returning registry-shaped dicts."""

    cache_namespace = "duckduckgo"

    def __init__(self, client=None, backends: tuple[str, ...] = ("duckduckgo", "bing", "brave")) -> None:
        self._client = client
        self._backends = tuple(backends)
        self.last_backend: str | None = None

    def _get_client(self):
        if self._client is None:
            from ddgs import DDGS  # noqa: PLC0415 — lazy, provider selected path

            self._client = DDGS()
        return self._client

    def search_web(self, query: str, max_results: int = 5) -> list[dict]:
        """Keyless search; the ddgs BACKENDS rotate, never the provider.

        DuckDuckGo's HTML endpoint is frequently blocked, so the other keyless
        ddgs backends (Bing, Brave) are tried in order before degrading.
        """
        last_error: Exception | None = None
        raw: list = []
        for backend in self._backends:
            try:
                candidate = self._get_client().text(
                    query, max_results=max_results, backend=backend
                )
                usable = [entry for entry in candidate or [] if not self._is_redirect(entry)]
                if usable:
                    raw = usable
                    self.last_backend = backend
                    break
                # Only ads/redirects came back: try the next keyless backend.
            except Exception as error:  # try the next keyless backend
                last_error = error
        else:
            error = last_error or RuntimeError("sem resultados")
            name = type(error).__name__.lower()
            message = str(error).lower()
            if "ratelimit" in name or "rate limit" in message or "429" in message:
                raise ProviderRateLimitError(
                    "A busca sem chave foi limitada. Aguarde ou escolha outro provedor em /settings."
                ) from error
            raise ProviderRequestError(
                f"A busca sem chave falhou ({type(error).__name__}). "
                "Tente novamente ou escolha outro provedor em /settings."
            ) from error
        results = []
        for entry in raw or []:
            url = entry.get("href") or entry.get("url") or ""
            if not url:
                continue
            results.append(
                {
                    "url": url,
                    "title": entry.get("title", ""),
                    "content": entry.get("body") or entry.get("content") or "",
                }
            )
        return results

    @staticmethod
    def _is_redirect(entry: dict) -> bool:
        """Ad/redirect links are never evidence: skip them as sources."""
        url = (entry.get("href") or entry.get("url") or "").lower()
        return (
            url.startswith("/")
            or "bing.com/aclick" in url
            or "search.brave.com/go" in url
            or "duckduckgo.com/l/" in url
        )
