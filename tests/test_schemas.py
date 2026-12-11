"""Task 2 (02-01): contract tests for `app.models.schemas` — the emit_* envelope.

Covers the mandated tool-call payload schemas from prompt §9.3:
EmitNotes/EmitNote, EmitReview/EmitReviewItem/Criterion, EmitPlan with
Outline/OutlineSection hierarchy, Briefing question cap, strict booleans,
extra="forbid" on every model, and the tool_parameters/tool_function helpers.

T-02-SC: zero new dependencies — tests exercise only pydantic.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

schemas = None
try:
    from app.models import schemas as _schemas  # type: ignore[no-redef]

    schemas = _schemas
except ImportError:
    schemas = None


def _sentinel() -> None:
    assert schemas is not None, (
        "app.models.schemas ainda não implementado — RED scaffold"
    )


# ---------- EmitNotes ----------


def test_emit_notes_validates_mandated_keys() -> None:
    _sentinel()
    payload = {
        "notes": [
            {
                "source_id": "src-1",
                "sub_question": "Qual a origem do fenômeno?",
                "evidence": "Trecho citado da fonte",
                "why_relevant": "Responde a sub-pergunta",
            },
            {
                "source_id": "src-2",
                "sub_question": "Qual o impacto?",
                "evidence": "Trecho 2",
                "why_relevant": "Mantém a cadeia",
            },
        ]
    }
    model = schemas.EmitNotes.model_validate(payload)
    assert len(model.notes) == 2
    assert model.notes[0].source_id == "src-1"
    assert model.notes[1].why_relevant == "Mantém a cadeia"


def test_emit_notes_rejects_missing_source_id() -> None:
    _sentinel()
    with pytest.raises(ValidationError):
        schemas.EmitNotes.model_validate(
            {
                "notes": [
                    {"sub_question": "Pergunta", "evidence": "Trecho", "why_relevant": "Relevância"}
                ]
            }
        )


def test_emit_notes_empty_list_validates() -> None:
    _sentinel()
    model = schemas.EmitNotes.model_validate({"notes": []})
    assert model.notes == []


# ---------- Criterion / EmitReviewItem / EmitReview ----------


def test_emit_review_rejects_strict_bool_met() -> None:
    _sentinel()
    with pytest.raises(ValidationError):
        schemas.Criterion.model_validate({"criterion": "Critério A", "met": 1, "reason": "met por inteiro"})
    with pytest.raises(ValidationError):
        schemas.Criterion.model_validate({"criterion": "Critério A", "met": "true", "reason": "met por string"})
    ok = schemas.Criterion.model_validate({"criterion": "Critério A", "met": True, "reason": "verificado"})
    assert ok.met is True


def test_emit_review_requires_reason_when_unmet() -> None:
    _sentinel()
    with pytest.raises(ValidationError):
        schemas.Criterion.model_validate({"criterion": "Critério B", "met": False})
    with pytest.raises(ValidationError):
        schemas.Criterion.model_validate({"criterion": "Critério B", "met": False, "reason": "   "})


def test_emit_review_item_shape() -> None:
    _sentinel()
    with pytest.raises(ValidationError):
        schemas.EmitReviewItem.model_validate({"section": "Contexto"})
    # FULL shape with an empty criteria list (LLM-05/T-02-02): the refusal is
    # attributable to the criteria min_length alone (missing-field refusals
    # prove nothing — this exact payload validated before the constraint).
    with pytest.raises(ValidationError):
        schemas.EmitReviewItem.model_validate(
            {"section": "Contexto", "criteria": [], "open_subquestions": []}
        )


def test_emit_review_rejects_empty_sections() -> None:
    _sentinel()
    # An evaporated emit_review (`{"sections": []}`) is schema-illegal and
    # can never reach the stop gate as a validated payload (T-02-02).
    with pytest.raises(ValidationError):
        schemas.EmitReview.model_validate({"sections": []})


def test_emit_review_validates_full_payload() -> None:
    _sentinel()
    payload = {
        "sections": [
            {
                "section": "Contexto",
                "criteria": [
                    {"criterion": "Fonte primária", "met": False, "reason": "Falta fonte primária"},
                ],
                "open_subquestions": ["Qual fonte primária?", "Existe repositório oficial?"],
            }
        ]
    }
    model = schemas.EmitReview.model_validate(payload)
    item = model.sections[0]
    assert item.section == "Contexto"
    assert item.criteria[0].met is False
    assert item.criteria[0].reason == "Falta fonte primária"
    assert item.open_subquestions == ["Qual fonte primária?", "Existe repositório oficial?"]


# ---------- EmitPlan / Outline / Briefing ----------


def test_emit_plan_hierarchical_shape() -> None:
    _sentinel()
    plan = schemas.EmitPlan.model_validate(
        {
            "objective": "Mapear o panorama",
            "success_criteria": ["Pelo menos 3 fontes verificáveis"],
            "outline": {"sections": [{"title": "Origem", "subquestions": ["Onde surgiu?"]}]},
        }
    )
    assert plan.outline.sections[0].subquestions == ["Onde surgiu?"]

    schema = schemas.EmitPlan.model_json_schema()
    defs = schema["$defs"]
    assert "Outline" in defs
    assert "OutlineSection" in defs
    assert schema["properties"]["outline"]["$ref"] == "#/$defs/Outline"
    assert defs["Outline"]["properties"]["sections"]["items"]["$ref"] == "#/$defs/OutlineSection"
    assert set(defs["OutlineSection"]["required"]) == {"title", "subquestions"}

    with pytest.raises(ValidationError):
        schemas.OutlineSection.model_validate({"title": "Sem subquestões"})
    with pytest.raises(ValidationError):
        schemas.EmitPlan.model_validate({"objective": "o", "outline": {"sections": []}})


def test_briefing_scope_folds_structured_shapes_into_text() -> None:
    base = {"objective": "Objetivo", "audience": "Público"}
    folded = schemas.Briefing.model_validate(
        {
            **base,
            "scope": {
                "inclui": ["custo", "instalação"],
                "exclui": ["geração comercial"],
            },
        }
    )
    assert isinstance(folded.scope, str)
    assert "custo" in folded.scope and "instalação" in folded.scope
    assert "geração comercial" in folded.scope

    as_list = schemas.Briefing.model_validate({**base, "scope": ["custo", "instalação"]})
    assert isinstance(as_list.scope, str)
    assert "custo" in as_list.scope


def test_briefing_shape_and_question_cap() -> None:
    _sentinel()
    base = {"objective": "Objetivo", "audience": "Público", "scope": "Escopo"}
    default = schemas.Briefing.model_validate(base)
    assert default.clarifying_questions == []
    full = schemas.Briefing.model_validate({"clarifying_questions": ["q1", "q2"], **base})
    assert full.clarifying_questions == ["q1", "q2"]
    with pytest.raises(ValidationError):
        schemas.Briefing.model_validate({"clarifying_questions": ["q1", "q2", "q3"], **base})
    with pytest.raises(ValidationError):
        schemas.Briefing.model_validate({"objective": "Objetivo", "audience": "Público"})


def test_outline_preserves_ordered_titles() -> None:
    _sentinel()
    outline = schemas.Outline.model_validate(
        {
            "sections": [
                {"title": "Origem", "subquestions": ["a"]},
                {"title": "Avanços", "subquestions": ["b"]},
                {"title": "Limitações", "subquestions": []},
            ]
        }
    )
    assert [s.title for s in outline.sections] == ["Origem", "Avanços", "Limitações"]


# ---------- Helpers / envelope guarantees ----------


def test_tool_schema_helpers() -> None:
    _sentinel()
    params = schemas.tool_parameters(schemas.EmitNotes)
    assert params == schemas.EmitNotes.model_json_schema()
    assert params["type"] == "object"

    fn = schemas.tool_function("emit_notes", "Estrutura as notas de pesquisa", schemas.EmitNotes)
    assert fn["type"] == "function"
    assert fn["function"]["name"] == "emit_notes"
    assert fn["function"]["description"] == "Estrutura as notas de pesquisa"
    assert fn["function"]["parameters"] == schemas.EmitNotes.model_json_schema()


def test_validation_error_is_catchable_for_retry() -> None:
    _sentinel()
    with pytest.raises(ValidationError):
        schemas.EmitNotes.model_validate({"notes": [{"source_id": {"detalhe": "não é string"}}]})


def test_emit_models_forbid_unknown_fields() -> None:
    _sentinel()
    with pytest.raises(ValidationError):
        schemas.EmitNote.model_validate(
            {
                "source_id": "src",
                "sub_question": "q",
                "evidence": "e",
                "why_relevant": "w",
                "extra": "campo não permitido",
            }
        )
    with pytest.raises(ValidationError):
        schemas.Criterion.model_validate({"criterion": "c", "met": True, "reason": "r", "bogus": 1})
