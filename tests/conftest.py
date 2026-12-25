"""Pytest harness wiring for the live-only app.

The app has one mode: live (real LLM + real web search). There are no
fixture transcripts and no scripted provider tree anymore.

- Tests that touch a real provider are marked `@pytest.mark.live` and are
  skipped automatically when the live configuration is incomplete (missing
  `LLM_MODEL`, `LLM_API_KEY` or `TAVILY_API_KEY`). The skip reason names the
  first missing setting, exactly like the app's refusal.
- Pure unit tests keep running without credentials: they use in-test doubles
  or plain data, never the network.
- `settings_offline` builds a deliberately unconfigured Settings for the
  refusal-path tests (hermetic: `_env_file=None` disables the repo `.env`).
"""

from __future__ import annotations

import pytest


def _live_decision():
    """Evaluate the live configuration without importing the app package."""
    from app.config import Settings
    from core.rules import evaluate_live

    try:
        return evaluate_live(Settings())
    except Exception as error:  # invalid .env values also mean "not ready"
        from core.rules import LiveDecision

        return LiveDecision(False, f"configuração inválida: {error}")


def pytest_collection_modifyitems(config, items) -> None:  # noqa: ANN001
    """Skip `live` tests when real credentials are not configured."""
    decision = _live_decision()
    if decision.allowed:
        return
    skip = pytest.mark.skip(reason=f"live providers not configured: {decision.reason}")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def live_settings():
    """Real Settings from `.env`/environment; skips when incomplete."""
    from app.config import Settings
    from core.rules import require_live

    settings = Settings()
    require_live(settings)
    return settings


@pytest.fixture()
def settings_offline(monkeypatch):
    """Fully unconfigured Settings built from explicit test env (hermetic).

    `_env_file=None` disables the repo `.env` explicitly, so no host file
    can leak into a test regardless of the documented setup flow.
    """
    from app.config import Settings

    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    return Settings(_env_file=None)
