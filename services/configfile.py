"""`meridian.json` persistence: atomic saves, repair-friendly loads, snapshots.

`load_raw` never raises — a broken file is data + an error message, so the app
can still boot and `/settings` can repair it. `save_raw` validates BEFORE
writing and replaces the file atomically, so a rejected save leaves the
previous configuration byte-identical. `merged_for_save` starts from the file
(or from a snapshot of the currently effective settings on the first save) and
deep-merges the form data, which is what keeps unrelated settings intact and
unknown keys preserved.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from core.meridian import ConfigError, load_meridian, validate_meridian

FILE_NAME = "meridian.json"


def config_path(root: Path) -> Path:
    return Path(root) / FILE_NAME


def load_raw(root: Path) -> tuple[dict, str | None]:
    """Return (data, error_message); never raises."""
    try:
        return load_meridian(config_path(root)), None
    except ConfigError as error:
        return {}, "; ".join(error.problems)


def save_raw(root: Path, data: Mapping) -> None:
    """Validate then atomically replace `meridian.json` (UTF-8, indent=2)."""
    problems = validate_meridian(data)
    if problems:
        raise ConfigError(problems)
    path = config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(dict(data), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def snapshot_from_settings(settings) -> dict:
    """Full non-secret JSON view of the currently effective settings.

    Secret fields carry the environment variable NAME, never the value.
    """
    research = getattr(settings, "research_model", "") or settings.llm_model
    writing = getattr(settings, "writing_model", "") or settings.llm_model
    endpoints = {
        stage: {
            key: value
            for key, value in entry.items()
            if key in ("base_url", "api_key_env")  # never the resolved secret
        }
        for stage, entry in (getattr(settings, "stage_endpoints", {}) or {}).items()
    }
    # First saves materialize explicit group endpoints (no shared-key fallback
    # once meridian.json exists), pre-filled from the legacy shared endpoint.
    shared_env = getattr(settings, "llm_api_key_env", "") or "LLM_API_KEY"
    tavily_env = getattr(settings, "tavily_api_key_env", "") or "TAVILY_API_KEY"
    for group in ("research", "writing"):
        endpoints.setdefault(
            group, {"base_url": settings.llm_base_url, "api_key_env": shared_env}
        )
    return {
        "llm": {
            "base_url": settings.llm_base_url,
            "api_key_env": shared_env,
            "models": {
                "research": research,
                "writing": writing,
                "overrides": dict(getattr(settings, "stage_models", {}) or {}),
            },
            "endpoints": endpoints,
        },
        "search": {
            "provider": getattr(settings, "search_provider", "tavily") or "tavily",
            "duckduckgo": {"max_results": getattr(settings, "search_max_results", 5)},
            "searxng": {"base_url": getattr(settings, "searxng_base_url", "")},
            "tavily": {
                "api_key_env": tavily_env,
                "depth": getattr(settings, "search_depth", "basic"),
                "max_results": getattr(settings, "search_max_results", 5),
            },
        },
        "pipeline": {
            "max_rounds": settings.max_rounds,
            "max_tool_steps": settings.max_tool_steps,
            "concurrency": settings.concurrency,
            "hard_timeout": settings.hard_timeout,
        },
        "budget": {
            "max_llm_calls": settings.max_llm_calls,
            "max_search_calls": settings.max_search_calls,
            "daily_llm_call_limit": settings.daily_llm_call_limit,
            "requests_per_minute": settings.requests_per_minute,
        },
        "output": {
            "language": settings.output_language,
            "include_images": getattr(settings, "include_images", True),
            "store_reasoning": settings.store_reasoning,
            "show_thinking": getattr(settings, "show_thinking", True),
            "use_tool_calling": settings.use_tool_calling,
        },
        "integrations": {
            "app_token_env": "APP_TOKEN",
            "webhook_url": settings.webhook_url,
        },
    }


def _deep_merge(base: dict, overlay: Mapping) -> dict:
    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = _deep_merge(dict(merged[key]), value)
        else:
            merged[key] = value
    return merged


def with_effective_defaults(data: Mapping | None, settings) -> dict:
    """File data overlaid on the effective settings (for form display).

    Keys absent from a partial `meridian.json` show the value actually in
    effect (including boolean defaults), so saving the form never turns an
    absent checkbox into an explicit `false`.
    """
    return _deep_merge(snapshot_from_settings(settings), data or {})


def merged_for_save(root: Path, form_data: Mapping, settings) -> dict:
    """Existing file (or first-save snapshot) with `form_data` deep-merged."""
    data, error = load_raw(root)
    if error or not data:
        data = snapshot_from_settings(settings)
    return _deep_merge(data, form_data)
