"""Field map for the `/settings` form (HTTP layer only).

Dotted JSON paths are the single source shared by the template (labels/values)
and the parser (POST → nested dict). Empty text fields stay empty strings —
`Settings` treats them as undefined; empty numeric fields are omitted so the
existing value survives the deep merge.
"""

from __future__ import annotations

from collections.abc import Mapping

from core.meridian import SEARCH_PROVIDERS

STAGE_NAMES = ("scope", "interview", "plan", "round", "review", "write", "polish")

TEXT_FIELDS = (
    "llm.base_url",
    "llm.api_key_env",
    "llm.models.research",
    "llm.models.writing",
    "llm.endpoints.research.base_url",
    "llm.endpoints.research.api_key_env",
    "llm.endpoints.writing.base_url",
    "llm.endpoints.writing.api_key_env",
    "search.searxng.base_url",
    "search.tavily.api_key_env",
    "output.language",
    "integrations.app_token_env",
    "integrations.webhook_url",
) + tuple(f"llm.models.overrides.{stage}" for stage in STAGE_NAMES) + tuple(
    f"llm.endpoints.{stage}.{part}"
    for stage in STAGE_NAMES
    for part in ("base_url", "api_key_env")
)

INT_FIELDS = (
    "pipeline.max_rounds",
    "pipeline.max_tool_steps",
    "pipeline.concurrency",
    "pipeline.hard_timeout",
    "budget.max_llm_calls",
    "budget.max_search_calls",
    "budget.daily_llm_call_limit",
    "budget.requests_per_minute",
    "search.tavily.max_results",
    "search.duckduckgo.max_results",
)

BOOL_FIELDS = (
    "output.use_tool_calling",
    "output.store_reasoning",
    "output.include_images",
)

SELECT_FIELDS = {
    "search.provider": SEARCH_PROVIDERS,
    "search.tavily.depth": ("basic", "advanced"),
}


def flatten(data: Mapping, prefix: str = "") -> dict[str, object]:
    """Nested mapping → dotted-path values (template-friendly)."""
    flat: dict[str, object] = {}
    for key, value in data.items():
        path = f"{prefix}{key}"
        if isinstance(value, Mapping):
            flat.update(flatten(value, f"{path}."))
        else:
            flat[path] = value
    return flat


def _assign(target: dict, path: str, value: object) -> None:
    parts = path.split(".")
    cursor = target
    for part in parts[:-1]:
        cursor = cursor.setdefault(part, {})
    cursor[parts[-1]] = value


def parse_form(form: Mapping) -> dict:
    """POST data → nested meridian.json fragment. Raises ValueError on bad input."""
    data: dict = {}
    for path in TEXT_FIELDS:
        if path in form:
            _assign(data, path, str(form.get(path, "")).strip())
    for path in INT_FIELDS:
        raw = str(form.get(path, "") or "").strip()
        if not raw:
            continue
        try:
            _assign(data, path, int(raw))
        except ValueError as error:
            raise ValueError(f"{path} deve ser um inteiro — recebido: {raw!r}") from error
    # Booleans are applied only when the output section was actually posted;
    # a partial (provider-only) POST must not reset them (absent checkbox =
    # unchecked only within that section).
    if form.get("output.__present"):
        for path in BOOL_FIELDS:
            _assign(data, path, bool(form.get(path)))
    for path, choices in SELECT_FIELDS.items():
        value = str(form.get(path, "") or "").strip()
        if not value:
            continue
        if value not in choices:
            raise ValueError(f"valor inválido para {path}: {value!r}")
        _assign(data, path, value)
    return data
