"""Preset matrix — the D-16 style set (plan 02-05 Task 2).

Proven behaviors of services/presets.py + the {style_preset} seam:

- all three presets (blog default, technical, executive) load and validate
  against the REAL repo files: identity frontmatter + non-blank body with
  the style's distinctive instruction marker;
- the default is blog (D-16) and the unknown-style refusal is the typed
  pt-BR error listing the D-16 set;
- every frontmatter contract breach fails closed with the typed
  MalformedPresetError (missing/unclosed/blank/unknown-key/blank-value/
  empty-body/identity-divergence/missing-file) — malformed repo content
  NEVER flows into a stage prompt (the plan's preset→prompt boundary);
- {style_preset} substitution reaches the writer prompt for each of the
  three styles: the preset BODY (not the frontmatter) is what the model
  sees, the token binds fully (P13).

Offline only: no network, no real provider client anywhere.
"""

from __future__ import annotations

import pytest

from app.agents.writer import WriterAgent
from app.config import Settings
from app.models.schemas import EmitPlan, Outline, OutlineSection
from core.providers import LLMResponse
from core.trace import TraceWriter
from services import presets
from services.presets import (
    KNOWN_STYLES,
    MalformedPresetError,
    UnknownStyleError,
    default_style_name,
    load_style,
)

# Each preset body's distinctive instruction marker (D-16 owner semantics:
# blog = narrative default, technical = denser/spec-leaning, executive =
# brief/high-signal).
DISTINCTIVE_MARKERS = {
    "blog": "Blog style (default)",
    "technical": "Technical style (dense, spec-leaning)",
    "executive": "Executive style (brief, high signal)",
}


# ---------- the real repo preset set loads + validates ----------


def test_all_three_presets_load_and_validate() -> None:
    for name in KNOWN_STYLES:
        preset = load_style(name)
        assert preset.name == name  # frontmatter identity matches the file
        assert preset.description  # non-blank description
        assert preset.body.strip()  # non-blank instruction body
        assert DISTINCTIVE_MARKERS[name] in preset.body


def test_default_style_is_blog() -> None:
    assert default_style_name == "blog"
    assert load_style(default_style_name).name == "blog"


def test_unknown_style_raises_typed_ptbr_error() -> None:
    with pytest.raises(UnknownStyleError) as excinfo:
        load_style("poetic")
    message = str(excinfo.value)
    assert "estilo desconhecido" in message
    for name in KNOWN_STYLES:
        assert name in message  # the refusal lists the D-16 set


# ---------- fail-closed frontmatter contract (repo-local boundary) ----------


@pytest.fixture
def styles_root(tmp_path, monkeypatch):
    """Redirect the loader to a temp styles dir for malformed-file cases."""
    root = tmp_path / "styles"
    root.mkdir()
    monkeypatch.setattr(presets, "_STYLES_ROOT", root)
    return root


def _preset(text: str, styles_root, name: str = "blog") -> None:
    (styles_root / f"{name}.md").write_text(text, encoding="utf-8")


def test_missing_frontmatter_is_rejected(styles_root) -> None:
    _preset("Instruções sem frontmatter algum.", styles_root)
    with pytest.raises(MalformedPresetError, match="frontmatter ausente"):
        load_style("blog")


def test_unclosed_frontmatter_is_rejected(styles_root) -> None:
    _preset("---\nname: blog\ndescription: d\n", styles_root)
    with pytest.raises(MalformedPresetError, match="não fechado"):
        load_style("blog")


def test_unknown_key_is_rejected(styles_root) -> None:
    _preset("---\nname: blog\ndescription: d\ntom: x\n---\ncorpo", styles_root)
    with pytest.raises(MalformedPresetError, match="chave desconhecida"):
        load_style("blog")


def test_blank_value_is_rejected(styles_root) -> None:
    _preset("---\nname: blog\ndescription:\n---\ncorpo", styles_root)
    with pytest.raises(MalformedPresetError, match="valor vazio"):
        load_style("blog")


def test_blank_line_inside_frontmatter_is_rejected(styles_root) -> None:
    _preset("---\nname: blog\n\ndescription: d\n---\ncorpo", styles_root)
    with pytest.raises(MalformedPresetError, match="linha em branco"):
        load_style("blog")


def test_empty_body_is_rejected(styles_root) -> None:
    _preset("---\nname: blog\ndescription: d\n---\n   \n", styles_root)
    with pytest.raises(MalformedPresetError, match="corpo do preset vazio"):
        load_style("blog")


def test_identity_divergence_is_rejected(styles_root) -> None:
    _preset("---\nname: technical\ndescription: d\n---\ncorpo", styles_root)
    with pytest.raises(MalformedPresetError, match="identidade divergente"):
        load_style("blog")


def test_missing_file_is_rejected(styles_root) -> None:
    with pytest.raises(MalformedPresetError, match="arquivo ausente"):
        load_style("blog")


# ---------- {style_preset} substitution reaches the writer prompt ----------


class RecordingLLM:
    """Tiny recording double serving one fixed non-empty prose response."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def chat(self, messages, tools=None, tool_choice=None, reasoning=False,
             parallel_tool_calls=None):
        self.calls.append({"messages": messages})
        return LLMResponse(
            content="## Panorama técnico\n\nProsa com citação [S2].",
            tool_calls=None, reasoning_details=None, usage={}, finish_reason="stop",
        )


_SECTION = OutlineSection(
    title="Panorama técnico", subquestions=["Quais tecnologias dominam?"],
)
_NOTES = [{
    "source_id": "S2", "sub_question": "Quais tecnologias dominam?",
    "evidence": "Painéis fotovoltaicos de silício dominam.",
    "why_relevant": "Responde à subpergunta técnica.", "round": 1,
}]


@pytest.mark.parametrize("style", sorted(KNOWN_STYLES))
def test_style_preset_substitution_reaches_the_writer_prompt(tmp_path, style) -> None:
    plan = EmitPlan(
        objective="Mapear o estado da arte",
        success_criteria=["Cada seção responde suas subperguntas"],
        outline=Outline(sections=[_SECTION]),
    )
    llm = RecordingLLM()
    with TraceWriter(tmp_path / "trace.json") as trace:
        writer = WriterAgent(
            stage="write", settings=Settings(_env_file=None),
            llm=llm, trace=trace, cache=None, plan=plan, briefing=None,
            notes=_NOTES, style_preset=style, artifacts_dir=None,
        )
        writer.run()

    assert len(llm.calls) == 1
    prompt = llm.calls[0]["messages"][0]["content"]
    assert DISTINCTIVE_MARKERS[style] in prompt  # the preset BODY shapes it
    assert "{style_preset}" not in prompt  # fully bound (P13: no residual token)
