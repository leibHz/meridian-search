"""Run profiles — the normal default and the owner's live-test preset (RUNT-05).

A profile is a DECLARATIVE bundle of the run knobs the owner already controls:
mode, perspective/turn/round/section caps and the per-run LLM call cap. The
`live-test` preset is the owner's explicit budget-safe way to validate live
mode once (eco pacing, 2 perspectives × 1 turn, 1 round, ≤3 sections, ≤40
LLM calls). It never changes the pipeline's contracts — it only narrows them.

`apply(settings)` returns a COPY of Settings with the profile's budget knobs
(`max_rounds`, `max_llm_calls`) applied; the §13 env contract stays closed
(no new fields). The remaining knobs ride on `RunContext` at the exact
consumption seams the Phase-2 decisions already locked (D-01: one lever, one
seam — max_perspectives/interview_turns/max_sections).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RunProfile:
    name: str
    mode: str = "parallel"
    max_perspectives: int = 3
    interview_turns: int = 2
    max_rounds: int | None = None
    max_sections: int | None = None
    max_llm_calls: int | None = None


PROFILES: dict[str, RunProfile] = {
    "normal": RunProfile(name="normal"),
    "live-test": RunProfile(
        name="live-test",
        mode="eco",
        max_perspectives=2,
        interview_turns=1,
        max_rounds=1,
        max_sections=3,
        max_llm_calls=40,
    ),
}

DEFAULT_PROFILE = "normal"


class UnknownProfileError(ValueError):
    """Fail-closed: an unknown profile never reaches a stage (D-16 posture)."""


def load_profile(name: str) -> RunProfile:
    """Return the named profile; unknown names refuse loudly."""
    try:
        return PROFILES[name]
    except KeyError as error:
        raise UnknownProfileError(
            f"perfil desconhecido {name!r} — use um de: {', '.join(sorted(PROFILES))}"
        ) from error


def apply_profile(settings, profile: RunProfile):
    """Return a Settings copy with the profile's budget knobs applied."""
    overrides = {}
    if profile.max_rounds is not None:
        overrides["max_rounds"] = profile.max_rounds
    if profile.max_llm_calls is not None:
        overrides["max_llm_calls"] = profile.max_llm_calls
    if not overrides:
        return settings
    return settings.model_copy(update=overrides)
