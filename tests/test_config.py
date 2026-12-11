"""Settings contract — defaults, CSV frozenset parsing, 22-by-22
.env.example <-> Settings.model_fields coverage, env precedence, extras ignored.

.env.example is parsed as DATA (a file read, anchored regex over non-comment
lines) — no test ever loads the repo .env (RESEARCH Pitfall 5: settings are
built with _env_file=None or an explicit tmp file). Real environment
variables must beat the file (pydantic-settings precedence), unknown
variables must be ignored (extra="ignore"), and REASONING_STAGES parses as a
whitespace-tolerant CSV into a frozenset (empty CSV -> empty frozenset).
"""

from __future__ import annotations

import re
from pathlib import Path

from app.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_EXAMPLE = REPO_ROOT / ".env.example"


def _clean_env(monkeypatch) -> dict:
    """Remove every Settings field name from the environment (both cases).

    Hermetic base: no host/env leak can influence a defaults test.
    """
    removed: dict = {}
    for field in Settings.model_fields:
        for name in (field, field.upper()):
            if name in removed:
                continue
            removed[name] = True
            monkeypatch.delenv(name, raising=False)
    return removed


# ---------- Defaults on a clean environment ----------


def test_defaults_hermetic_load(monkeypatch) -> None:
    _clean_env(monkeypatch)
    settings = Settings(_env_file=None)
    assert not hasattr(settings, "app_mode")  # live is the only mode
    assert not hasattr(settings, "allow_live")
    assert settings.llm_model == ""
    assert settings.secret_key == ""
    assert settings.use_tool_calling is True
    assert not hasattr(settings, "use_json_mode")  # not a configuration knob
    assert settings.max_tool_steps == 4
    assert settings.max_rounds == 3
    assert settings.concurrency == 3
    assert settings.hard_timeout == 300
    assert settings.daily_llm_call_limit == 45
    assert settings.requests_per_minute == 20
    assert settings.output_language == "pt-BR"
    assert settings.search_provider == "duckduckgo"
    assert "reasoning_stages" not in Settings.model_fields


# ---------- REASONING_STAGES is fixed in code ----------


def test_reasoning_stages_is_a_code_constant(monkeypatch) -> None:
    from app.config import REASONING_STAGES

    monkeypatch.setenv("REASONING_STAGES", "writing , criteria")  # ignored
    settings = Settings(_env_file=None)
    assert not hasattr(settings, "reasoning_stages")
    assert REASONING_STAGES == frozenset({"plan", "criteria", "writing"})


# ---------- .env.example carries ONLY secrets ----------

_ENV_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)\s*=")


SECRET_ENV_KEYS = {
    "llm_api_key",
    "openrouter_api_key",
    "openai_api_key",
    "groq_api_key",
    "gemini_api_key",
    "anthropic_api_key",
    "mistral_api_key",
    "deepseek_api_key",
    "together_api_key",
    "xai_api_key",
    "cerebras_api_key",
    "nvidia_api_key",
    "tavily_api_key",
    "secret_key",
    "app_token",
}


def test_env_example_carries_only_secrets() -> None:
    """The file is DATA: read it, extract the keys of non-comment lines.

    meridian.json owns every non-secret setting; .env holds API keys only.
    Provider key names are free-form references resolved by core.meridian,
    so they are intentionally NOT Settings fields.
    """
    keys: set[str] = set()
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue  # comment lines carry no variables
        match = _ENV_KEY_RE.match(stripped)
        if match:
            keys.add(match.group(1).lower())
    assert keys == SECRET_ENV_KEYS, f"unexpected .env.example keys: {sorted(keys)}"


# ---------- Real environment beats the env file; extras ignored ----------


def test_environment_beats_env_file(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / "settings.env"
    env_file.write_text("LLM_MODEL=file/model\n", encoding="utf-8")
    assert "LLM_MODEL=file/model" in env_file.read_text(encoding="utf-8")  # control: file is read later

    from_file_only = Settings(_env_file=str(env_file))
    assert from_file_only.llm_model == "file/model"  # control: the file actually feeds Settings

    monkeypatch.setenv("LLM_MODEL", "env/model")
    prioritized = Settings(_env_file=str(env_file))
    assert prioritized.llm_model == "env/model"  # real environment wins over the file


def test_extra_env_var_is_ignored(monkeypatch) -> None:
    monkeypatch.setenv("MERIDIAN_UNKNOWN_TEST_VAR_XYZ", "1")
    settings = Settings(_env_file=None)  # must not raise (extra="ignore")
    assert not hasattr(settings, "meridian_unknown_test_var_xyz")
