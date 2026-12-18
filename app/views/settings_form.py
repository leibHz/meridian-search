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
    "integrations.app_token_env",
    "integrations.webhook_url",
) + tuple(f"llm.models.overrides.{stage}" for stage in STAGE_NAMES) + tuple(
    f"llm.endpoints.{stage}.{part}"
    for stage in STAGE_NAMES
    for part in ("base_url", "api_key_env")
)

INT_MINIMUMS = {
    "pipeline.max_rounds": 1,
    "pipeline.max_tool_steps": 1,
    "pipeline.concurrency": 1,
    "pipeline.hard_timeout": 1,
    "budget.max_llm_calls": 0,
    "budget.max_search_calls": 0,
    "budget.daily_llm_call_limit": 1,
    "budget.requests_per_minute": 1,
    "search.tavily.max_results": 1,
    "search.duckduckgo.max_results": 1,
}

INT_FIELDS = tuple(INT_MINIMUMS)

BOOL_TRUTHY = frozenset({"1", "true", "on", "yes"})

BOOL_FIELDS = (
    "output.use_tool_calling",
    "output.show_thinking",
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
            value = int(raw)
        except ValueError as error:
            raise ValueError(f"{path} must be an integer — got: {raw!r}") from error
        minimum = INT_MINIMUMS[path]
        if value < minimum:
            raise ValueError(f"{path} must be at least {minimum} — got: {raw!r}")
        _assign(data, path, value)
    # Booleans are applied only when the output section was actually posted;
    # a partial (provider-only) POST must not reset them (absent checkbox =
    # unchecked only within that section). Only explicit truthy tokens count,
    # so values such as "false" or "0" never flip a checkbox on.
    if form.get("output.__present"):
        for path in BOOL_FIELDS:
            raw = str(form.get(path, "") or "").strip().lower()
            _assign(data, path, raw in BOOL_TRUTHY)
    for path, choices in SELECT_FIELDS.items():
        value = str(form.get(path, "") or "").strip()
        if not value:
            continue
        if value not in choices:
            raise ValueError(f"invalid value for {path}: {value!r}")
        _assign(data, path, value)
    return data
