"""Run profiles (RUNT-05): the live-test preset and the normal default."""

from __future__ import annotations

import pytest

from app.config import Settings
from services.profiles import (
    DEFAULT_PROFILE,
    PROFILES,
    UnknownProfileError,
    apply_profile,
    load_profile,
)


def test_live_test_profile_shape() -> None:
    profile = load_profile("live-test")
    assert profile.mode == "eco"
    assert profile.max_perspectives == 2
    assert profile.interview_turns == 1
    assert profile.max_rounds == 1
    assert profile.max_sections == 3
    assert profile.max_llm_calls == 40


def test_normal_profile_is_the_default() -> None:
    assert DEFAULT_PROFILE == "normal"
    assert load_profile("normal").max_rounds is None
    assert load_profile("normal").max_llm_calls is None
    assert set(PROFILES) == {"normal", "live-test"}


def test_apply_profile_returns_a_settings_copy() -> None:
    settings = Settings(_env_file=None)
    narrowed = apply_profile(settings, load_profile("live-test"))
    assert narrowed is not settings
    assert narrowed.max_rounds == 1
    assert narrowed.max_llm_calls == 40
    assert settings.max_rounds == 3
    assert settings.max_llm_calls == 0


def test_unknown_profile_refuses_loudly() -> None:
    with pytest.raises(UnknownProfileError):
        load_profile("turbo")
